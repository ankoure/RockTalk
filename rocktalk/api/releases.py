"""Data releases (#192): which snapshot of the data the API reads.

The pipeline writes the ``rocktalk`` schema and the feature parquets all day.
The API reads a release instead, which ``rocktalk/publish/publish_release.py``
publishes. A release is:

- a schema, ``release_<id>``, holding copies of the tables the API reads
  (``SERVED_TABLES``). ``map_unit_best`` becomes a table there, and
  ``map_unit_source_rank`` is copied too, so a later migration can't change
  a published release's answers;
- the feature parquets, copied to keys nothing overwrites
  (``published_parquet_key``). The release's ``dataset.s3_feature_key``
  points at those copies;
- a PMTiles archive at ``tiles_key_for(id)``, built from the release's own
  tables and parquets.

``rocktalk.data_release`` (migration 023) lists the releases, and the row
with ``is_current`` is the one served. For each transaction, the API puts
that release's schema in front of the connection's own ``search_path``
(``SEARCH_PATH_SQL``). Tables a release doesn't hold, such as ``api_key``,
and pg_trgm, which is installed in ``rocktalk``, still resolve to the
pipeline's schema. Before any release is published the API reads the
pipeline's tables, as it always did (``LIVE``).

Kept free of env / DB setup so tests can import it directly.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


log = logging.getLogger(__name__)

# The data tables the API reads. Each release schema holds all of them;
# publish_release.py checks this before a release can become current.
SERVED_TABLES = ("dataset", "map_unit", "map_unit_best", "feature_unit_codes")
# Unit groups (#220, #221; served since #222), which a release holds when the
# pipeline had them as it was published: unit_group and unit_group_member go
# together, map_unit_canonical (the view, copied as a table) can follow.
# A release published before their migrations has none and is still served,
# without groups (api/unit_groups.py checks which a release has).
GROUP_TABLES = ("unit_group", "unit_group_member", "map_unit_canonical")
# Records from unit descriptions (#236, migration 033): the release's map
# units' records, and the model runs that wrote them. A release published
# before the migration has neither, and serves no records.
EXTRACTION_TABLES = ("map_unit_extraction", "model_run")

SCHEMA_PREFIX = "release_"
RELEASE_ID = re.compile(r"\d{8}-\d{6}")
# How long the API keeps its answer to "which release is current". A switch
# reaches every request within this many seconds.
RELEASE_TTL_S = 30.0

# The current release, and whether its schema still exists. A schema that's
# gone must fail loudly: Postgres skips a missing schema in search_path, so
# queries would quietly read the pipeline's tables instead.
CURRENT_SQL = """
SELECT id, schema_name, tiles_key, snapshot_at, current_since, stats,
       to_regnamespace(schema_name) IS NOT NULL AS schema_exists
  FROM data_release
 WHERE is_current
"""
# One release by id, for DATA_RELEASE=<id>.
BY_ID_SQL = """
SELECT id, schema_name, tiles_key, snapshot_at, current_since, stats,
       to_regnamespace(schema_name) IS NOT NULL AS schema_exists
  FROM data_release
 WHERE id = :id AND status = 'ready'
"""
# Whether migration 023 has been applied.
TABLE_EXISTS_SQL = "SELECT to_regclass('data_release') IS NOT NULL"

# Puts :schema in front of the search_path the connection already has,
# returning no row if the schema doesn't exist. :is_local true lasts until
# the end of the transaction (the API); false, for the session (scripts).
SEARCH_PATH_SQL = """
SELECT set_config('search_path',
                  quote_ident(:schema) || ', ' || current_setting('search_path'),
                  :is_local)
 WHERE to_regnamespace(:schema) IS NOT NULL
"""


class ReleaseMissing(RuntimeError):
    """The release to serve has no schema, or no such release is ready."""


def new_release_id(now: datetime | None = None) -> str:
    """The id of a release whose build starts ``now`` (UTC): YYYYMMDD-HHMMSS."""
    now = now or datetime.now(timezone.utc)
    return now.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")


def check_release_id(release_id: str) -> str:
    if not RELEASE_ID.fullmatch(release_id or ""):
        raise ValueError(f"not a release id (YYYYMMDD-HHMMSS): {release_id!r}")
    return release_id


def schema_for(release_id: str) -> str:
    """``20261122-153000`` -> ``release_20261122_153000``. A plain lower-case
    identifier, so it never needs quoting."""
    return SCHEMA_PREFIX + check_release_id(release_id).replace("-", "_")


def tiles_key_for(release_id: str) -> str:
    return f"tiles/{check_release_id(release_id)}/features.pmtiles"


# The static files beside a tile archive (build_tiles.py, docs/tile_schema.md).
# places.json (build_places.py) is there when the build was given one.
STATIC_FILES = ("datasets.json", "vocab.json", "places.json")
UNITS_DIR = "units"


def files_key(tiles_key: str, name: str) -> str:
    """The key of a static file beside a tile archive: ``datasets.json``,
    ``vocab.json`` or ``units/<dataset_id>.json`` next to
    ``tiles/<release>/features.pmtiles``."""
    head, _, _ = tiles_key.rpartition("/")
    return f"{head}/{name}" if head else name


def published_parquet_key(dataset_id: str, etag: str) -> str:
    """Where a release keeps its copy of a dataset's parquet. The key is the
    source object's ETag, so the same bytes are copied once and shared by
    every release that has them, and a re-ingest's new bytes get a new key
    instead of overwriting one a release points at."""
    tag = etag.strip().strip('"')
    if not re.fullmatch(r"[0-9a-fA-F]+(-\d+)?", tag):
        raise ValueError(f"unexpected ETag for dataset {dataset_id}: {etag!r}")
    return f"features/published/dataset_id={dataset_id}/{tag.lower()}.parquet"


@dataclass(frozen=True)
class Release:
    """What the API serves. ``id`` None is ``LIVE``: the pipeline's own
    tables, before any release is published (or with DATA_RELEASE=live)."""

    id: str | None
    schema: str | None
    tiles_key: str | None
    snapshot_at: datetime | None = None
    current_since: datetime | None = None
    stats: Mapping[str, Any] = field(default_factory=dict)


LIVE = Release(None, None, None)


def release_from_row(row: Mapping[str, Any]) -> Release:
    """A ``CURRENT_SQL`` / ``BY_ID_SQL`` row -> Release, or ReleaseMissing if
    its schema is gone."""
    if not row["schema_exists"]:
        raise ReleaseMissing(
            f"release {row['id']}: schema {row['schema_name']} doesn't exist"
        )
    return Release(
        row["id"],
        row["schema_name"],
        row["tiles_key"],
        row["snapshot_at"],
        row["current_since"],
        dict(row["stats"] or {}),
    )


class CurrentRelease:
    """The release to serve, from ``lookup``, re-read every ``ttl`` seconds.

    When a re-read fails, the release already known keeps being served and
    the next re-read is a ``ttl`` later. Only the first read's error reaches
    the caller."""

    def __init__(
        self,
        lookup: Callable[[], Release],
        ttl: float = RELEASE_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._lookup = lookup
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._value: Release | None = None
        self._expires = 0.0

    def get(self) -> Release:
        value = self._value
        if value is not None and self._clock() < self._expires:
            return value
        with self._lock:  # one lookup at a time; the others wait for it
            if self._value is not None and self._clock() < self._expires:
                return self._value
            try:
                fresh = self._lookup()
            except Exception:
                if self._value is None:
                    raise
                log.warning(
                    "couldn't re-read the current data release; still serving %s",
                    self._value.id or "the pipeline's tables",
                    exc_info=True,
                )
            else:
                if self._value is not None and fresh.id != self._value.id:
                    log.info(
                        "data release: now serving %s (was %s)",
                        fresh.id or "the pipeline's tables",
                        self._value.id or "the pipeline's tables",
                    )
                self._value = fresh
            self._expires = self._clock() + self._ttl
            return self._value
