"""Publish a data release: the snapshot of the data the API serves (#192).

The pipeline writes the ``rocktalk`` schema and the feature parquets while
several sessions ingest, extract and harmonise at once. The API reads a
release instead (rocktalk/api/releases.py), which this script makes:

1. **Tables.** The tables the API reads are copied into a new schema,
   ``release_<id>``, in one REPEATABLE READ transaction so that they agree
   with each other. The release holds the ingested datasets, their map units,
   feature unit codes and borrowed descriptions (#224), ``map_unit_best`` as
   a table, and ``map_unit_source_rank``. Indexes, defaults and checks come along
   (``CREATE TABLE ... (LIKE ... INCLUDING ALL)``); generated columns
   (``map_unit.description_tsv``) are copied as stored values. Unit groups
   (#220, #221) come too when the pipeline has them: ``unit_group_member``
   for the released datasets, the groups those leave with two or more
   members (``member_count`` recounted), and the ``map_unit_canonical``
   view as a table (``copy_unit_groups``). So do the map units' records
   (#236): ``map_unit_extraction`` for the released units, and the
   ``model_run`` rows those name (``copy_extractions``). ``unit_search`` is
   built from the release's own units and groups: the rows and columns
   GET /units searches (``build_unit_search``, #201).
2. **Parquets.** Each dataset's parquet is copied within S3 to
   ``features/published/dataset_id=<id>/<etag>.parquet``, a key nothing
   overwrites, and the release's ``dataset.s3_feature_key`` points there. A
   parquet an earlier release already copied isn't copied again. The
   release's ``parquet_manifest`` table lists them all.
3. **Check.** The pipeline may have changed a dataset while this ran: its
   row, or its parquet after the snapshot. The release could then pair one
   version's parquet with another's metadata, so the publish fails and names
   the datasets. Publish again once that work is done; the parquets already
   copied are reused. The check runs again after the tile build.
4. **Tiles.** ``build_tiles.py --schema`` builds the archive from the
   release's own tables and parquets, to ``tiles/<id>/features.pmtiles``.
5. **Record and switch.** The release's tables are vacuumed and analysed,
   ``rocktalk_api`` gets read access to the schema, the ``data_release`` row
   (migration 023) becomes 'ready', and, unless ``--no-switch``, the release
   becomes the current one. The API notices within RELEASE_TTL_S (30 s).

A failed publish drops its schema and leaves its row 'failed', with the
reason in ``notes``.

Rolling back means switching to an older release. ``prune`` drops old
releases' schemas, parquet copies and tiles. Their rows stay, marked
'pruned', because reports record the release that answered them.

Needs migration 023, and CREATE on the database for rocktalk_pipeline
(deploy/pipeline_role.sql). Run ``publish`` on the batch runner: the tile
build reads every parquet, which is free there and egress on a workstation.
Run ``prune`` from a workstation: the runner's role can't delete objects.

    uv run python rocktalk/ops/batch_run.py submit --name publish -- python rocktalk/publish/publish_release.py publish
    uv run python rocktalk/publish/publish_release.py list
    uv run python rocktalk/publish/publish_release.py switch 20261122-153000   # or back to an older one
    uv run python rocktalk/publish/publish_release.py prune --keep 2 --dry-run

``publish --no-switch`` builds a release without serving it.
``--tiles-from KEY`` copies an existing archive instead of building one:
``current`` takes the current release's, for a release whose map units
changed but not its tile styling. Use it with care: the tiles' colours
come from the units' harmonised lithology.
``--places FILE`` puts a places.json from ``build_places.py`` beside the
tiles, for the map's "Go to a place" field: a build passes it to
``build_tiles.py --places``, and with ``--tiles-from`` it replaces the
copied archive's. Without it a built release has none, and a copied one
keeps its source's.
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError
from dotenv import load_dotenv
from sqlalchemy import Connection, Engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/publish/publish_release.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
from provenance import git_commit
from api.releases import (
    EXTRACTION_TABLES,
    GROUP_TABLES,
    SERVED_TABLES,
    check_release_id,
    new_release_id,
    published_parquet_key,
    STATIC_FILES,
    UNITS_DIR,
    files_key,
    schema_for,
    tiles_key_for,
)
from api.search import SEARCH_TABLE, unit_search_table_sql
from api.tiles import CACHE_CONTROL


load_dotenv()
log = logging.getLogger("publish_release")

REPO = Path(__file__).resolve().parents[2]
PUBLISHED_PREFIX = "features/published/"

# The tables copied as they are, with their indexes, defaults and checks,
# and which of their rows: the ingested datasets (every API query filters on
# that), and those datasets' rows of the others. {dst} is the release schema.
COPIED_TABLES = (
    ("dataset", "status = 'ingested'"),
    ("map_unit", "dataset_id IN (SELECT id FROM {dst}.dataset)"),
    ("feature_unit_codes", "dataset_id IN (SELECT id FROM {dst}.dataset)"),
    # Borrowed descriptions (#224, migration 030), whose lending row is in
    # the release too. The API borrows only from a release that has this
    # table (catalog.BORROW_TABLE_SQL), so older releases keep serving.
    (
        "unit_description_borrow",
        "dataset_id IN (SELECT id FROM {dst}.dataset) "
        "AND map_unit_id IN (SELECT id FROM {dst}.map_unit)",
    ),
)
# Functions the API's queries call by name. The release keeps its own copy,
# so a migration that changes the pipeline's can't change a release's answers.
COPIED_FUNCTIONS = ("map_unit_source_rank(text)",)
# Roles that read releases: the deployed API's, and the group that outside
# people's read-only logins belong to (deploy/reader_role.sql).
READER_ROLES = ("rocktalk_api", "rocktalk_reader")

# A dataset row that differs in any of these between the snapshot and the
# end of the publish was re-ingested, or retagged, meanwhile.
FINGERPRINT = (
    "status",
    "s3_feature_key",
    "feature_count",
    "unit_column",
    "ingested_at",
)

COPY_WORKERS = 16
# Releases switched away from within this long are kept by prune: an API
# process can still be serving one for RELEASE_TTL_S after a switch.
RECENTLY_RETIRED = timedelta(hours=1)
# A 'building' row older than this is a publish that died, not one running.
STALE_BUILD = timedelta(hours=12)


class PublishError(RuntimeError):
    pass


# --------------------------------------------------------------- the tables


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass
class Snapshot:
    snapshot_at: datetime
    source_schema: str
    # dataset id -> its FINGERPRINT columns, as the release copied them
    datasets: dict[str, dict[str, Any]]
    counts: dict[str, int]


def insertable_columns(conn: Connection, table: str) -> str:
    """The table's columns, minus generated ones, as a select list."""
    return conn.execute(
        text("""
        SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum)
          FROM pg_attribute
         WHERE attrelid = CAST(:t AS regclass) AND attnum > 0
           AND NOT attisdropped AND attgenerated = ''
    """),
        {"t": table},
    ).scalar()


def function_ddl(definition: str, src: str, dst: str) -> str:
    """``pg_get_functiondef``'s CREATE OR REPLACE FUNCTION src.f(...) ->
    CREATE FUNCTION dst.f(...), the same function in the release schema."""
    head = f"CREATE OR REPLACE FUNCTION {src}."
    if not definition.startswith(head):
        raise PublishError(
            f"unexpected function definition: {definition.splitlines()[0]!r}"
        )
    return f"CREATE FUNCTION {dst}." + definition[len(head) :]


def table_exists(conn: Connection, qualified: str) -> bool:
    return conn.execute(
        text("SELECT to_regclass(:t) IS NOT NULL"), {"t": qualified}
    ).scalar()


def copy_unit_groups(conn: Connection, src: str, dst: str) -> dict[str, int]:
    """Copy the pipeline's unit groups into the release, on the snapshot's
    connection, if it has them (migration 026; the canonical view, 027).

    Only members in the release's datasets are kept, and a group needs two
    of them to be one: the rest are dropped, and each group's member_count
    is recounted. Ids stay the pipeline's (the tiles carry them). The
    canonical view becomes a table of the remaining members' rows."""
    if not (
        table_exists(conn, f"{src}.unit_group")
        and table_exists(conn, f"{src}.unit_group_member")
    ):
        log.info("no unit groups in %s (migration 026): the release has none", src)
        return {}
    counts = {}
    # INCLUDING ALL brings the indexes: the key, and the one by group_id.
    conn.execute(
        text(
            f"CREATE TABLE {dst}.unit_group_member "
            f"(LIKE {src}.unit_group_member INCLUDING ALL EXCLUDING GENERATED)"
        )
    )
    cols = insertable_columns(conn, f"{dst}.unit_group_member")
    conn.execute(
        text(
            f"INSERT INTO {dst}.unit_group_member ({cols}) SELECT {cols} FROM {src}.unit_group_member "
            f"WHERE dataset_id IN (SELECT id FROM {dst}.dataset)"
        )
    )
    conn.execute(
        text(f"""
        DELETE FROM {dst}.unit_group_member
         WHERE group_id IN (SELECT group_id FROM {dst}.unit_group_member
                             GROUP BY group_id HAVING count(*) < 2)""")
    )
    # A release never makes groups, so the id is a plain column here.
    conn.execute(
        text(
            f"CREATE TABLE {dst}.unit_group (LIKE {src}.unit_group "
            "INCLUDING ALL EXCLUDING IDENTITY EXCLUDING GENERATED)"
        )
    )
    cols = insertable_columns(conn, f"{dst}.unit_group")
    counts["unit_group"] = conn.execute(
        text(
            f"INSERT INTO {dst}.unit_group ({cols}) SELECT {cols} FROM {src}.unit_group "
            f"WHERE id IN (SELECT group_id FROM {dst}.unit_group_member)"
        )
    ).rowcount
    conn.execute(
        text(f"""
        UPDATE {dst}.unit_group g SET member_count = c.n
          FROM (SELECT group_id, count(*) AS n FROM {dst}.unit_group_member GROUP BY group_id) c
         WHERE c.group_id = g.id AND g.member_count IS DISTINCT FROM c.n""")
    )
    counts["unit_group_member"] = conn.execute(
        text(f"SELECT count(*) FROM {dst}.unit_group_member")
    ).scalar()
    if table_exists(conn, f"{src}.map_unit_canonical"):
        counts["map_unit_canonical"] = conn.execute(
            text(f"""
            CREATE TABLE {dst}.map_unit_canonical AS
            SELECT c.* FROM {src}.map_unit_canonical c
              JOIN {dst}.unit_group_member m USING (dataset_id, unit_code_norm)""")
        ).rowcount
        conn.execute(
            text(
                f"CREATE UNIQUE INDEX ON {dst}.map_unit_canonical "
                "(dataset_id, unit_code_norm)"
            )
        )
    else:
        log.info(
            "no map_unit_canonical in %s (migration 027): groups without canonical text",
            src,
        )
    return counts


def copy_extractions(conn: Connection, src: str, dst: str) -> dict[str, int]:
    """Copy the records of the release's map units into it (#236, migration
    033), on the snapshot's connection, and the model runs that wrote them.
    A pipeline without the tables gives a release without them."""
    if not all(table_exists(conn, f"{src}.{t}") for t in EXTRACTION_TABLES):
        log.info(
            "no map_unit_extraction in %s (migration 033): the release has no records",
            src,
        )
        return {}
    counts = {}
    conn.execute(
        text(
            f"CREATE TABLE {dst}.map_unit_extraction "
            f"(LIKE {src}.map_unit_extraction INCLUDING ALL)"
        )
    )
    cols = insertable_columns(conn, f"{dst}.map_unit_extraction")
    counts["map_unit_extraction"] = conn.execute(
        text(
            f"INSERT INTO {dst}.map_unit_extraction ({cols}) SELECT {cols} "
            f"FROM {src}.map_unit_extraction WHERE map_unit_id IN (SELECT id FROM {dst}.map_unit)"
        )
    ).rowcount
    # A release never runs a model, so the id is a plain column here.
    conn.execute(
        text(
            f"CREATE TABLE {dst}.model_run "
            f"(LIKE {src}.model_run INCLUDING ALL EXCLUDING IDENTITY)"
        )
    )
    cols = insertable_columns(conn, f"{dst}.model_run")
    counts["model_run"] = conn.execute(
        text(
            f"INSERT INTO {dst}.model_run ({cols}) SELECT {cols} FROM {src}.model_run "
            f"WHERE id IN (SELECT model_run_id FROM {dst}.map_unit_extraction)"
        )
    ).rowcount
    return counts


def build_unit_search(conn: Connection, dst: str) -> dict[str, int]:
    """Build the release's search table from its own ``map_unit`` and, if it
    has them, its unit groups (``search.unit_search_table_sql``, #201). Run
    it after ``copy_unit_groups``, on the snapshot's connection."""
    groups = table_exists(conn, f"{dst}.unit_group_member")
    rows = 0
    for statement in unit_search_table_sql(dst, groups):
        result = conn.execute(text(statement))
        if statement.startswith("INSERT"):
            rows = result.rowcount
    return {SEARCH_TABLE: rows}


def snapshot_tables(engine: Engine, dst: str) -> Snapshot:
    """Create schema ``dst`` with copies of the tables the API reads, all
    from one snapshot of the database."""
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with conn.begin():
            # Behind another session's migration, give up rather than queue
            # every reader behind this.
            conn.execute(text("SET LOCAL lock_timeout = '60s'"))
            snapshot_at, src_name = conn.execute(
                text("SELECT now(), current_schema()")
            ).one()
            src = _ident(src_name)
            conn.execute(text(f"CREATE SCHEMA {dst}"))
            counts = {}
            for table, where in COPIED_TABLES:
                # A release never changes, so a generated column is copied
                # as a plain one, with the values it has, not recomputed.
                conn.execute(
                    text(
                        f"CREATE TABLE {dst}.{table} "
                        f"(LIKE {src}.{table} INCLUDING ALL EXCLUDING GENERATED)"
                    )
                )
                cols = insertable_columns(conn, f"{dst}.{table}")
                counts[table] = conn.execute(
                    text(
                        f"INSERT INTO {dst}.{table} ({cols}) SELECT {cols} FROM {src}.{table} "
                        f"WHERE {where.format(dst=dst)}"
                    )
                ).rowcount
            # A view over the whole map_unit table in the pipeline; a table
            # here, since the release never changes.
            counts["map_unit_best"] = conn.execute(
                text(
                    f"CREATE TABLE {dst}.map_unit_best AS SELECT * FROM {src}.map_unit_best "
                    f"WHERE dataset_id IN (SELECT id FROM {dst}.dataset)"
                )
            ).rowcount
            conn.execute(
                text(
                    f"CREATE UNIQUE INDEX ON {dst}.map_unit_best (dataset_id, unit_code_norm)"
                )
            )
            counts.update(copy_unit_groups(conn, src, dst))
            counts.update(copy_extractions(conn, src, dst))
            counts.update(build_unit_search(conn, dst))
            for sig in COPIED_FUNCTIONS:
                ddl = conn.execute(
                    text("SELECT pg_get_functiondef(CAST(:f AS regprocedure))"),
                    {"f": f"{src}.{sig}"},
                ).scalar()
                conn.execute(text(function_ddl(ddl, src_name, dst)))
            rows = (
                conn.execute(
                    text(
                        f"SELECT id::text AS id, {', '.join(FINGERPRINT)} FROM {dst}.dataset"
                    )
                )
                .mappings()
                .all()
            )
            counts["features"] = int(
                conn.execute(
                    text(f"SELECT coalesce(sum(feature_count), 0) FROM {dst}.dataset")
                ).scalar()
            )
    return Snapshot(
        snapshot_at,
        src_name,
        {r["id"]: {k: r[k] for k in FINGERPRINT} for r in rows},
        counts,
    )


# ------------------------------------------------------------- the parquets


@dataclass(frozen=True)
class S3Object:
    etag: str
    last_modified: datetime
    size: int


@dataclass(frozen=True)
class Parquet:
    dataset_id: str
    source_key: str
    source_etag: str
    source_last_modified: datetime
    size: int
    key: str
    copied: bool


def list_objects(s3, bucket: str, prefix: str) -> dict[str, S3Object]:
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=prefix
    ):
        for o in page.get("Contents", []):
            out[o["Key"]] = S3Object(o["ETag"], o["LastModified"], o["Size"])
    return out


def plan_parquets(
    sources: Mapping[str, str], listing: Mapping[str, S3Object]
) -> tuple[list[tuple[Parquet, bool]], list[str]]:
    """For each dataset id -> its parquet's key: the release's copy, and
    whether it has to be made (no earlier release copied those bytes).
    Also the datasets whose parquet isn't in the bucket."""
    plan, missing = [], []
    for did, key in sorted(sources.items()):
        obj = listing.get(key)
        if obj is None:
            missing.append(did)
            continue
        target = published_parquet_key(did, obj.etag)
        exists = target in listing
        plan.append(
            (
                Parquet(
                    did,
                    key,
                    obj.etag,
                    obj.last_modified,
                    obj.size,
                    target,
                    copied=not exists,
                ),
                not exists,
            )
        )
    return plan, missing


def copy_parquets(
    s3, bucket: str, plan: list[tuple[Parquet, bool]], workers: int = COPY_WORKERS
) -> list[str]:
    """Make the copies the plan needs, each of exactly the version listed
    (CopySourceIfMatch). Returns the datasets whose parquet changed since."""
    changed: list[str] = []

    def one(p: Parquet) -> None:
        try:
            s3.copy_object(
                Bucket=bucket,
                Key=p.key,
                CopySource={"Bucket": bucket, "Key": p.source_key},
                CopySourceIfMatch=p.source_etag,
                MetadataDirective="COPY",
            )
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("PreconditionFailed", "412"):
                changed.append(p.dataset_id)
                return
            raise

    todo = [p for p, needed in plan if needed]
    with ThreadPoolExecutor(max(1, workers)) as pool:
        for i, _ in enumerate(pool.map(one, todo), 1):
            if i % 200 == 0:
                log.info("copied %d/%d parquets", i, len(todo))
    return sorted(changed)


def record_parquets(engine: Engine, dst: str, parquets: list[Parquet]) -> None:
    """The release's parquet_manifest, and its datasets pointed at the copies."""
    with engine.begin() as conn:
        conn.execute(
            text(f"""
            CREATE TABLE {dst}.parquet_manifest (
                dataset_id UUID PRIMARY KEY,
                source_key VARCHAR(1024) NOT NULL,     -- where the pipeline keeps it
                source_etag VARCHAR(128) NOT NULL,
                source_last_modified TIMESTAMPTZ NOT NULL,
                size BIGINT NOT NULL,
                key VARCHAR(1024) NOT NULL,            -- the release's copy
                copied BOOLEAN NOT NULL                -- FALSE: an earlier release's copy
            )""")
        )
        if parquets:
            conn.execute(
                text(f"""
                INSERT INTO {dst}.parquet_manifest
                VALUES (CAST(:dataset_id AS uuid), :source_key, :source_etag,
                        :source_last_modified, :size, :key, :copied)"""),
                [asdict(p) for p in parquets],
            )
        n = conn.execute(
            text(f"""
            UPDATE {dst}.dataset d SET s3_feature_key = m.key
              FROM {dst}.parquet_manifest m WHERE m.dataset_id = d.id""")
        ).rowcount
        if n != len(parquets):
            raise PublishError(
                f"pointed {n} datasets at copies, expected {len(parquets)}"
            )
        conn.execute(
            text(
                f"COMMENT ON TABLE {dst}.parquet_manifest IS "
                "'The feature parquets of this data release (#192)'"
            )
        )


# ------------------------------------------------------------------ checks


def _show(v: Any) -> str:
    return (
        v.isoformat(sep=" ", timespec="seconds") if isinstance(v, datetime) else repr(v)
    )


def changed_datasets(
    snapshot: Mapping[str, Mapping[str, Any]],
    live: Mapping[str, Mapping[str, Any]],
    parquets: Iterable[Parquet],
    snapshot_at: datetime,
) -> dict[str, str]:
    """Datasets the pipeline changed after the snapshot -> what changed.

    A row that now differs was re-ingested or retagged during the publish.
    A parquet written after the snapshot belongs to an ingest the snapshot
    doesn't have. Either way the release could pair one version's parquet
    with another's rows."""
    out: dict[str, str] = {}
    for did, before in snapshot.items():
        now = live.get(did)
        if now is None:
            out[did] = "dataset row deleted"
            continue
        diff = [k for k in FINGERPRINT if before.get(k) != now.get(k)]
        if diff:
            out[did] = "row changed: " + ", ".join(
                f"{k} {_show(before.get(k))} -> {_show(now.get(k))}" for k in diff
            )
    for p in parquets:
        if p.source_last_modified > snapshot_at and p.dataset_id not in out:
            out[p.dataset_id] = (
                f"parquet written {p.source_last_modified:%Y-%m-%d %H:%M:%S}, "
                f"after the snapshot ({snapshot_at:%H:%M:%S})"
            )
    return out


def live_fingerprints(
    engine: Engine, schema: str, ids: list[str]
) -> dict[str, dict[str, Any]]:
    q = text(
        f"SELECT id::text AS id, {', '.join(FINGERPRINT)} FROM {_ident(schema)}.dataset "
        "WHERE id = ANY(CAST(:ids AS uuid[]))"
    )
    with engine.connect() as conn:
        return {
            r["id"]: {k: r[k] for k in FINGERPRINT}
            for r in conn.execute(q, {"ids": ids}).mappings()
        }


def check_unchanged(
    engine: Engine, snap: Snapshot, parquets: list[Parquet], s3, bucket: str
) -> None:
    """PublishError if the pipeline changed a released dataset, or a parquet
    copy the release points at is gone (a prune that ran meanwhile)."""
    live = live_fingerprints(engine, snap.source_schema, sorted(snap.datasets))
    changed = changed_datasets(snap.datasets, live, parquets, snap.snapshot_at)
    if changed:
        lines = "\n".join(
            f"  {did}: {why}" for did, why in sorted(changed.items())[:50]
        )
        raise PublishError(
            f"{len(changed)} datasets changed while publishing; publish again "
            f"when the pipeline work on them is done:\n{lines}"
        )
    present = list_objects(s3, bucket, PUBLISHED_PREFIX)
    gone = [p.dataset_id for p in parquets if p.key not in present]
    if gone:
        raise PublishError(
            f"{len(gone)} parquet copies disappeared (did a prune run?): "
            + ", ".join(gone[:20])
        )


def schema_problems(conn: Connection, schema: str) -> list[str]:
    """What a release schema lacks that the API needs. The unit group
    tables are optional (a release from before them is served without
    groups), but unit_group and unit_group_member come as a pair. So are
    the record tables (#236), which come as a pair too."""
    problems = []
    for t in SERVED_TABLES:
        if not table_exists(conn, f"{schema}.{t}"):
            problems.append(f"no table {schema}.{t}")
    for sig in COPIED_FUNCTIONS:
        if (
            conn.execute(
                text("SELECT to_regprocedure(:f)"), {"f": f"{schema}.{sig}"}
            ).scalar()
            is None
        ):
            problems.append(f"no function {schema}.{sig}")
    groups = [t for t in GROUP_TABLES if table_exists(conn, f"{schema}.{t}")]
    problems += group_table_problems(schema, groups)
    records = [t for t in EXTRACTION_TABLES if table_exists(conn, f"{schema}.{t}")]
    if records and len(records) != len(EXTRACTION_TABLES):
        problems.append(
            f"{schema} has {', '.join(records)} but not all of "
            f"{', '.join(EXTRACTION_TABLES)}"
        )
    if problems:
        return problems
    for role in READER_ROLES:
        if not conn.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
        ).first():
            continue
        for t in (*SERVED_TABLES, *groups, *records):
            if not conn.execute(
                text("SELECT has_table_privilege(:r, :t, 'SELECT')"),
                {"r": role, "t": f"{schema}.{t}"},
            ).scalar():
                problems.append(f"{role} can't read {schema}.{t}")
    return problems


def group_table_problems(schema: str, present: Iterable[str]) -> list[str]:
    """A release's unit group tables (``present``) must be none of them, or
    unit_group and unit_group_member at least."""
    present = set(present)
    if present and not {"unit_group", "unit_group_member"} <= present:
        missing = sorted({"unit_group", "unit_group_member"} - present)
        return [
            f"{schema} has {', '.join(sorted(present))} but no {', '.join(missing)}"
        ]
    return []


def vacuum_release(engine: Engine, schema: str) -> None:
    """VACUUM (ANALYZE) every table in the release's schema. A new table has
    no statistics for the planner and no visibility map until autovacuum
    gets to it; without the map, GET /units's check for a better row of a
    unit reads the table, not only the index on no_description (#201)."""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        tables = (
            conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = :s"),
                {"s": schema},
            )
            .scalars()
            .all()
        )
        for table in tables:
            conn.execute(text(f"VACUUM (ANALYZE) {_ident(schema)}.{_ident(table)}"))


def grant_readers(engine: Engine, schema: str) -> None:
    with engine.begin() as conn:
        for role in READER_ROLES:
            if conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
            ).first():
                conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {_ident(role)}"))
                conn.execute(
                    text(
                        f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {_ident(role)}"
                    )
                )
            else:
                log.warning("no role %s here: nothing granted to it", role)


def object_size(s3, bucket: str, key: str) -> int | None:
    try:
        return s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in (
            "404",
            "NoSuchKey",
            "403",
            "AccessDenied",
        ):
            return None
        raise


# ------------------------------------------------------------------- tiles

PLACES_FILE = "places.json"


def build_tiles(schema: str, tiles_key: str, workdir: Path, args) -> None:
    """build_tiles.py on the release's tables, uploaded to ``tiles_key``."""
    cmd = [
        sys.executable,
        str(Path(__file__).with_name("build_tiles.py")),
        "--schema",
        schema,
        "--out",
        str(workdir / "features.pmtiles"),
        "--workdir",
        str(workdir / "build"),
        "--upload",
        "--tiles-key",
        tiles_key,
    ]
    if args.jobs:
        cmd += ["--jobs", str(args.jobs)]
    if args.allow_failures:
        cmd.append("--allow-failures")
    if args.places:
        cmd += ["--places", str(args.places)]
    log.info("building tiles: %s", " ".join(cmd))
    code = subprocess.run(cmd).returncode
    # build_tiles exits 1 when a dataset couldn't be read, even if
    # --allow-failures let it upload the rest.
    if code not in (0, 1) or (code == 1 and not args.allow_failures):
        raise PublishError(
            f"build_tiles.py exited {code}; nothing was uploaded "
            "(--allow-failures to publish without the datasets it couldn't read)"
        )


def copy_tiles(s3, bucket: str, source_key: str, tiles_key: str) -> None:
    """Another archive as this release's, with its static files
    (docs/tile_schema.md) if it has them. Archives built before them have
    none: the map asks the API for those releases' units."""
    if object_size(s3, bucket, source_key) is None:
        raise PublishError(f"--tiles-from: no s3://{bucket}/{source_key}")
    log.info("copying tiles s3://%s/%s -> %s", bucket, source_key, tiles_key)
    s3.copy(
        {"Bucket": bucket, "Key": source_key},
        bucket,
        tiles_key,
        ExtraArgs={
            "ContentType": "application/vnd.pmtiles",
            "CacheControl": CACHE_CONTROL,
            "MetadataDirective": "REPLACE",
        },
    )
    names = [
        n
        for n in STATIC_FILES
        if object_size(s3, bucket, files_key(source_key, n)) is not None
    ]
    units = files_key(source_key, UNITS_DIR + "/")
    names += [
        k[len(files_key(source_key, "")) :] for k in list_objects(s3, bucket, units)
    ]
    if not names:
        log.warning(
            "no static files beside s3://%s/%s: the copied archive is older than them",
            bucket,
            source_key,
        )
    for n in names:  # their headers as they are: gzipped JSON
        s3.copy(
            {"Bucket": bucket, "Key": files_key(source_key, n)},
            bucket,
            files_key(tiles_key, n),
        )
    log.info("copied %d static files beside the archive", len(names))


def put_places(s3, bucket: str, places: Path, tiles_key: str) -> str:
    """``--places`` beside a copied archive, as build_tiles.py uploads the
    static files: gzipped JSON. Returns its key."""
    key = files_key(tiles_key, PLACES_FILE)
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=gzip.compress(places.read_bytes(), mtime=0),
        ContentType="application/json",
        ContentEncoding="gzip",
        CacheControl=CACHE_CONTROL,
    )
    log.info("uploaded %s as s3://%s/%s", places, bucket, key)
    return key


def check_places(places: Path | None) -> None:
    """SystemExit before anything is made if ``--places`` isn't a JSON file."""
    if places is None:
        return
    try:
        json.loads(places.read_bytes())
    except OSError as e:
        raise SystemExit(f"--places: can't read {places}: {e.strerror}") from e
    except ValueError as e:
        raise SystemExit(f"--places: {places} isn't JSON: {e}") from e


# -------------------------------------------------------------- the commands


def preflight(conn: Connection) -> None:
    """SystemExit, with what to do, if this database can't take a release."""
    if not conn.execute(
        text("SELECT to_regclass('data_release') IS NOT NULL")
    ).scalar():
        raise SystemExit(
            "no data_release table: apply rocktalk/migrations/023_data_release.sql"
        )
    if not conn.execute(
        text("SELECT has_database_privilege(current_database(), 'CREATE')")
    ).scalar():
        user = conn.execute(text("SELECT current_user")).scalar()
        raise SystemExit(
            f"{user} can't create schemas: as postgres, run "
            "deploy/pipeline_role.sql again (it grants CREATE on the database)"
        )


def current_row(conn: Connection) -> Mapping | None:
    return (
        conn.execute(text("SELECT * FROM data_release WHERE is_current"))
        .mappings()
        .first()
    )


def publish(engine: Engine, s3, bucket: str, args) -> int:
    rid = new_release_id()
    dst = schema_for(rid)
    tiles_key = tiles_key_for(rid)
    t0 = time.monotonic()
    check_places(args.places)
    with engine.begin() as conn:
        preflight(conn)
        tiles_from = args.tiles_from
        if tiles_from == "current":
            cur = current_row(conn)
            if cur is None or not cur["tiles_key"]:
                raise SystemExit("--tiles-from current: no current release")
            tiles_from = cur["tiles_key"]
        conn.execute(
            text("""
            INSERT INTO data_release (id, schema_name, status, git_commit, notes)
            VALUES (:id, :schema, 'building', :commit, :notes)"""),
            {"id": rid, "schema": dst, "commit": git_commit(), "notes": args.notes},
        )
    log.info("release %s: building schema %s", rid, dst)

    workdir = Path(tempfile.mkdtemp(prefix=f"publish_{rid}_", dir=args.workdir))
    try:
        snap = snapshot_tables(engine, dst)
        log.info(
            "snapshot at %s: %s",
            snap.snapshot_at.isoformat(timespec="seconds"),
            ", ".join(f"{n:,} {t}" for t, n in snap.counts.items()),
        )

        sources = {
            did: fp["s3_feature_key"]
            for did, fp in snap.datasets.items()
            if fp["s3_feature_key"]
        }
        plan, missing = plan_parquets(sources, list_objects(s3, bucket, "features/"))
        if missing:
            raise PublishError(
                f"{len(missing)} parquets aren't in the bucket: "
                + ", ".join(missing[:20])
            )
        todo = [p for p, needed in plan if needed]
        log.info(
            "parquets: %d, %d to copy (%.2f GB); the rest are earlier releases' copies",
            len(plan),
            len(todo),
            sum(p.size for p in todo) / 1e9,
        )
        changed = copy_parquets(s3, bucket, plan, args.copy_workers)
        if changed:
            raise PublishError(
                f"{len(changed)} parquets changed while publishing; publish "
                "again when the pipeline work on them is done: "
                + ", ".join(changed[:20])
            )
        parquets = [p for p, _ in plan]
        record_parquets(engine, dst, parquets)
        check_unchanged(engine, snap, parquets, s3, bucket)

        if tiles_from:
            copy_tiles(s3, bucket, tiles_from, tiles_key)
            if args.places:
                put_places(s3, bucket, args.places, tiles_key)
        else:
            build_tiles(dst, tiles_key, workdir, args)
        tiles_bytes = object_size(s3, bucket, tiles_key)
        if tiles_bytes is None:
            raise PublishError(f"no tiles at s3://{bucket}/{tiles_key}")
        # Again: the tile build takes a while, and a re-ingest that started
        # before the snapshot may only have committed since.
        check_unchanged(engine, snap, parquets, s3, bucket)

        vacuum_release(engine, dst)
        grant_readers(engine, dst)
        with engine.connect() as conn:
            problems = schema_problems(conn, dst)
        if problems:
            raise PublishError("; ".join(problems))
        stats = {
            "datasets": snap.counts["dataset"],
            "map_units": snap.counts["map_unit"],
            "map_unit_best": snap.counts["map_unit_best"],
            "unit_search": snap.counts.get(SEARCH_TABLE),
            "feature_unit_codes": snap.counts["feature_unit_codes"],
            "borrowed_descriptions": snap.counts["unit_description_borrow"],
            "unit_groups": snap.counts.get("unit_group"),
            "unit_group_members": snap.counts.get("unit_group_member"),
            "map_unit_canonical": snap.counts.get("map_unit_canonical"),
            "unit_records": snap.counts.get("map_unit_extraction"),
            "model_runs": snap.counts.get("model_run"),
            "features": snap.counts["features"],
            "parquets": len(parquets),
            "parquet_bytes": sum(p.size for p in parquets),
            "parquets_copied": len(todo),
            "parquet_bytes_copied": sum(p.size for p in todo),
            "tiles_bytes": tiles_bytes,
            "tiles_from": tiles_from,
            "seconds": round(time.monotonic() - t0),
        }
        with engine.begin() as conn:
            conn.execute(
                text("""
                UPDATE data_release
                   SET status = 'ready', tiles_key = :tiles_key, snapshot_at = :snapshot_at,
                       ready_at = now(), stats = CAST(:stats AS jsonb)
                 WHERE id = :id"""),
                {
                    "id": rid,
                    "tiles_key": tiles_key,
                    "snapshot_at": snap.snapshot_at,
                    "stats": json.dumps(stats),
                },
            )
    except BaseException as e:
        reason = f"{type(e).__name__}: {e}"
        log.error("release %s failed: %s", rid, reason)
        _fail(engine, rid, dst, reason)
        if isinstance(e, PublishError):
            return 1
        raise
    finally:
        if not args.keep:
            shutil.rmtree(workdir, ignore_errors=True)

    log.info(
        "release %s is ready (%.0f min): %s",
        rid,
        (time.monotonic() - t0) / 60,
        json.dumps(stats),
    )
    if args.no_switch:
        log.info("not switching: serve it with `publish_release.py switch %s`", rid)
        return 0
    return switch(engine, s3, bucket, rid)


def _fail(engine: Engine, rid: str, dst: str, reason: str) -> None:
    """Drop a failed release's schema and record why. Parquet copies stay:
    the next publish reuses them, and prune deletes any no release uses."""
    try:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {dst} CASCADE"))
            conn.execute(
                text("""
                UPDATE data_release
                   SET status = 'failed', notes = concat_ws(E'\\n', notes, CAST(:why AS text))
                 WHERE id = :id"""),
                {"id": rid, "why": reason[:4000]},
            )
    except Exception:
        log.exception("couldn't clean up release %s; prune will", rid)


def switch(engine: Engine, s3, bucket: str, rid: str) -> int:
    """Make release ``rid`` the one the API serves."""
    check_release_id(rid)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL lock_timeout = '10s'"))
        rows = (
            conn.execute(
                text(
                    "SELECT * FROM data_release WHERE id = :id OR is_current FOR UPDATE"
                ),
                {"id": rid},
            )
            .mappings()
            .all()
        )
        row = next((r for r in rows if r["id"] == rid), None)
        if row is None:
            raise SystemExit(f"no release {rid}")
        if row["status"] != "ready":
            raise SystemExit(f"release {rid} is {row['status']}, not ready")
        if row["is_current"]:
            print(f"release {rid} is already current")
            return 0
        problems = schema_problems(conn, row["schema_name"])
        if not row["tiles_key"] or object_size(s3, bucket, row["tiles_key"]) is None:
            problems.append(f"no tiles at s3://{bucket}/{row['tiles_key']}")
        if problems:
            raise SystemExit(f"release {rid} can't be served: " + "; ".join(problems))
        previous = next((r["id"] for r in rows if r["is_current"]), None)
        conn.execute(
            text(
                "UPDATE data_release SET is_current = FALSE, retired_at = now() "
                "WHERE is_current"
            )
        )
        conn.execute(
            text(
                "UPDATE data_release SET is_current = TRUE, current_since = now() "
                "WHERE id = :id"
            ),
            {"id": rid},
        )
    print(f"release {rid} is now current. The API serves it within 30 s.")
    if previous:
        print(
            f"to roll back: uv run python rocktalk/publish/publish_release.py switch {previous}"
        )
    return 0


def list_releases(engine: Engine) -> int:
    with engine.connect() as conn:
        rows = (
            conn.execute(text("SELECT * FROM data_release ORDER BY id DESC"))
            .mappings()
            .all()
        )
    if not rows:
        print("no releases yet: publish one with `publish_release.py publish`")
        return 0
    print(
        f"{'release':<16} {'status':<8} {'':<7} {'snapshot (UTC)':<16} {'datasets':>8} "
        f"{'units':>7} {'parquets':>8} {'copied':>6} {'tiles MB':>8}  commit"
    )
    for r in rows:
        s = r["stats"] or {}
        snap = (
            r["snapshot_at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
            if r["snapshot_at"]
            else ""
        )
        tiles = f"{s['tiles_bytes'] / 1e6:,.0f}" if s.get("tiles_bytes") else ""
        print(
            f"{r['id']:<16} {r['status']:<8} {'current' if r['is_current'] else '':<7} "
            f"{snap:<16} {s.get('datasets', ''):>8} {s.get('map_units', ''):>7} "
            f"{s.get('parquets', ''):>8} {s.get('parquets_copied', ''):>6} {tiles:>8}  "
            f"{(r['git_commit'] or '')[:9]}"
        )
        if r["ready_at"] is None and r["notes"] and r["status"] != "building":  # failed
            print(f"{'':<16} {r['notes'].splitlines()[-1][:110]}")
    return 0


def prune_plan(
    rows: list[Mapping], keep: int, now: datetime
) -> tuple[list[Mapping], list[Mapping]]:
    """(kept, dropped) releases. Kept: the current one, the ``keep`` newest
    other ready ones, and any switched away from within RECENTLY_RETIRED.
    Dropped: the other ready and failed ones, and builds that died. Raises
    PublishError while a publish is running: it may be reusing parquet
    copies no finished release lists."""
    running = [
        r["id"]
        for r in rows
        if r["status"] == "building" and now - r["created_at"] < STALE_BUILD
    ]
    if running:
        raise PublishError(
            f"a publish is running ({', '.join(running)}); prune after it ends"
        )
    ready = sorted(
        (r for r in rows if r["status"] == "ready"), key=lambda r: r["id"], reverse=True
    )
    kept_ids = {r["id"] for r in ready if r["is_current"]}
    kept_ids |= {r["id"] for r in [r for r in ready if not r["is_current"]][:keep]}
    kept_ids |= {
        r["id"]
        for r in ready
        if r["retired_at"] is not None and now - r["retired_at"] < RECENTLY_RETIRED
    }
    kept = [r for r in ready if r["id"] in kept_ids]
    dropped = [r for r in rows if r["id"] not in kept_ids and r["status"] != "pruned"]
    return kept, dropped


def prune(engine: Engine, s3, bucket: str, keep: int, dry_run: bool) -> int:
    with engine.connect() as conn:
        rows = (
            conn.execute(text("SELECT *, now() AS db_now FROM data_release"))
            .mappings()
            .all()
        )
        if not rows:
            print("no releases")
            return 0
        try:
            kept, dropped = prune_plan(rows, keep, rows[0]["db_now"])
        except PublishError as e:
            raise SystemExit(str(e)) from None
        referenced: set[str] = set()
        for r in kept:
            referenced |= set(
                conn.execute(
                    text(f"SELECT key FROM {r['schema_name']}.parquet_manifest")
                ).scalars()
            )
    published = list_objects(s3, bucket, PUBLISHED_PREFIX)
    orphans = sorted(k for k in published if k not in referenced)
    tiles = sorted(
        k for r in dropped for k in list_objects(s3, bucket, f"tiles/{r['id']}/")
    )
    print(f"keeping {len(kept)} releases: {', '.join(r['id'] for r in kept) or 'none'}")
    print(
        f"dropping {len(dropped)}: {', '.join(r['id'] + ' (' + r['status'] + ')' for r in dropped) or 'none'}"
    )
    print(
        f"deleting {len(orphans)} parquet copies no kept release uses "
        f"({sum(published[k].size for k in orphans) / 1e9:.2f} GB) and {len(tiles)} tile archives"
    )
    if dry_run:
        print("dry run: nothing changed")
        return 0
    for r in dropped:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {r['schema_name']} CASCADE"))
            # A failed release's notes keep why it failed.
            conn.execute(
                text("UPDATE data_release SET status = 'pruned' WHERE id = :id"),
                {"id": r["id"]},
            )
    keys = orphans + tiles
    for i in range(0, len(keys), 1000):
        resp = s3.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": k} for k in keys[i : i + 1000]], "Quiet": True},
        )
        for err in resp.get("Errors", []):
            log.error("couldn't delete %s: %s", err.get("Key"), err.get("Message"))
    print("done")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("publish", help="build a release and serve it")
    p.add_argument(
        "--no-switch", action="store_true", help="build it, but don't serve it yet"
    )
    p.add_argument(
        "--tiles-from",
        metavar="KEY",
        help="copy this tile archive instead of building one; `current` for the "
        "current release's",
    )
    p.add_argument(
        "--allow-failures",
        action="store_true",
        help="publish tiles without the datasets build_tiles.py couldn't read",
    )
    p.add_argument(
        "--places",
        type=Path,
        help="a places.json from build_places.py to put beside the tiles "
        "(build_tiles.py --places); with --tiles-from it replaces the copied one",
    )
    p.add_argument("--jobs", type=int, help="build_tiles.py --jobs")
    p.add_argument("--copy-workers", type=int, default=COPY_WORKERS)
    p.add_argument(
        "--workdir", type=Path, help="where the tile build writes (default: a temp dir)"
    )
    p.add_argument("--keep", action="store_true", help="keep the tile build's files")
    p.add_argument("--notes", help="a note to keep with the release")
    sub.add_parser("list", help="the releases, newest first")
    p = sub.add_parser("switch", help="serve this release (also to roll back)")
    p.add_argument("release")
    p = sub.add_parser(
        "prune", help="drop old releases' schemas, parquet copies and tiles"
    )
    p.add_argument(
        "--keep",
        type=int,
        default=2,
        help="ready releases to keep besides the current one (default 2)",
    )
    p.add_argument(
        "--dry-run", action="store_true", help="say what would go, change nothing"
    )
    args = ap.parse_args(argv)

    engine, s3, bucket = connect.engine_s3_bucket(
        config=BotoConfig(max_pool_connections=2 * COPY_WORKERS)
    )
    if args.cmd == "publish":
        return publish(engine, s3, bucket, args)
    if args.cmd == "list":
        return list_releases(engine)
    if args.cmd == "switch":
        try:
            check_release_id(args.release)
        except ValueError as e:
            raise SystemExit(str(e)) from None
        return switch(engine, s3, bucket, args.release)
    if args.keep < 0:
        raise SystemExit("--keep can't be negative")
    return prune(engine, s3, bucket, args.keep, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
