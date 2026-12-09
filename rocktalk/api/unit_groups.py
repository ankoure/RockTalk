"""Unit groups (#219, #222): one map unit mapped on several neighbouring
sheets, served as one unit.

The pipeline writes the groups: ``unit_group`` and ``unit_group_member``
(#220, migration 026; ``group_units.py``) and the ``map_unit_canonical``
view (#221, migration 027), which gives each grouped occurrence the
``map_unit`` row whose text stands for its copies. A data release copies
all three (``publish_release.py``), the view as a table.

**Old releases.** A release published before those migrations has none of
these tables. Postgres resolves a table that's missing from the release's
schema in the next schema on the search_path, the pipeline's, so a plain
query would pair the pipeline's groups with an old release's units. Every
caller therefore asks ``group_tables`` first, which only counts a table that
sits beside ``map_unit``, and leaves groups out when it says no.

**Groups in a release.** Only members whose dataset is ingested count (a
release holds only those), and a group left with one member there is
served as an ungrouped unit.

Like search.py, this module does no env, DB or S3 setup of its own; each
function takes an open connection.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from .catalog import DATASET_INFO_KEYS, feature_codes, unit_info
from .search import locate_unit_features


# Each table counts only if it resolves to the schema map_unit resolves to:
# the release's own, or the pipeline's when it's read directly. The last
# three columns aren't about groups: whether that map_unit has migration
# 031's no_description, which the search reads (search.build_units_sql),
# whether the data has the units' records (#236, migration 033), and whether
# it has the search table a release is published with (#201).
GROUP_TABLES_SQL = """
SELECT coalesce(g.relnamespace = mu.relnamespace AND m.relnamespace = mu.relnamespace, FALSE)
           AS groups,
       coalesce(c.relnamespace = mu.relnamespace, FALSE) AS canonical,
       EXISTS (SELECT 1 FROM pg_attribute a
                WHERE a.attrelid = c.oid AND a.attname = 'numbers_differ' AND NOT a.attisdropped)
           AS numbers_differ,
       EXISTS (SELECT 1 FROM pg_attribute a
                WHERE a.attrelid = mu.oid AND a.attname = 'no_description' AND NOT a.attisdropped)
           AS no_description,
       coalesce(x.relnamespace = mu.relnamespace AND r.relnamespace = mu.relnamespace, FALSE)
           AS records,
       coalesce(s.relnamespace = mu.relnamespace, FALSE) AS search_table
  FROM pg_class mu
  LEFT JOIN pg_class g ON g.oid = to_regclass('unit_group')
  LEFT JOIN pg_class m ON m.oid = to_regclass('unit_group_member')
  LEFT JOIN pg_class c ON c.oid = to_regclass('map_unit_canonical')
  LEFT JOIN pg_class x ON x.oid = to_regclass('map_unit_extraction')
  LEFT JOIN pg_class r ON r.oid = to_regclass('model_run')
  LEFT JOIN pg_class s ON s.oid = to_regclass('unit_search')
 WHERE mu.oid = to_regclass('map_unit')
"""

# The groups of some occurrences.
GROUP_OF_SQL = """
SELECT m.dataset_id::text AS dataset_id, m.unit_code_norm, m.group_id
  FROM unit_group_member m
 WHERE m.dataset_id = ANY(CAST(:ids AS uuid[])) AND m.unit_code_norm = ANY(:norms)
"""

# Every member of some groups whose dataset is ingested, with its map, and
# each group's label: the row that names the whole group (#221), if it's
# in an ingested dataset too.
MEMBERS_SQL = """
SELECT m.group_id, g.kind, m.dataset_id::text AS dataset_id, m.unit_code_norm, m.text_variant,
       d.title, d.authors, d.publisher, d.series, d.publication_date, d.map_scale,
       d.classification, d.source_url,
       d.s3_feature_key IS NOT NULL AS has_parquet, d.unit_column,
       lab.id::text AS label_unit_id, lab.unit_code_norm AS label_code_norm,
       lab.name AS label_name
  FROM unit_group_member m
  JOIN unit_group g ON g.id = m.group_id
  JOIN dataset d ON d.id = m.dataset_id AND d.status = 'ingested'
  LEFT JOIN (map_unit lab JOIN dataset ld ON ld.id = lab.dataset_id AND ld.status = 'ingested')
         ON lab.id = g.canonical_map_unit_id
 WHERE m.group_id = ANY(CAST(:gids AS integer[]))
 ORDER BY m.group_id, d.title, m.dataset_id
"""

# The canonical row of some occurrences' text (#221). The view falls back
# to the occurrence's own best row, so an occurrence with no row here isn't
# grouped. {differ} leaves out variants whose copies state different
# numbers ("30 feet" on one sheet, "20 feet" on the next): there each
# sheet's own text stands.
CANONICAL_SQL = """
SELECT c.dataset_id::text AS dataset_id, c.unit_code_norm,
       c.canonical_map_unit_id::text AS canonical_unit_id
  FROM map_unit_canonical c
 WHERE c.dataset_id = ANY(CAST(:ids AS uuid[])) AND c.unit_code_norm = ANY(:norms){differ}
"""
NOT_DIFFERING = " AND NOT c.numbers_differ"

# The canonical text itself, for exports.
CANONICAL_TEXT_SQL = """
SELECT c.dataset_id::text AS dataset_id, c.unit_code_norm, mu.description
  FROM map_unit_canonical c
  JOIN map_unit mu ON mu.id = c.canonical_map_unit_id
 WHERE c.dataset_id = ANY(CAST(:ids AS uuid[])) AND c.unit_code_norm = ANY(:norms){differ}
"""

Key = tuple[str, str]  # (dataset_id, unit_code_norm): one occurrence of a unit


@dataclass(frozen=True)
class GroupTables:
    """Which of the group tables the connection's data has."""

    groups: bool = False  # unit_group and unit_group_member (#220)
    canonical: bool = False  # map_unit_canonical (#221)
    numbers_differ: bool = False  # ... with its numbers_differ column
    no_description: bool = False  # map_unit.no_description (migration 031, #201)
    records: bool = False  # map_unit_extraction and model_run (migration 033, #236)
    search_table: bool = False  # unit_search (search.unit_search_table_sql, #201)


NO_GROUPS = GroupTables()


def group_tables(conn) -> GroupTables:
    row = conn.execute(text(GROUP_TABLES_SQL)).first()
    if row is None:  # no map_unit at all
        return NO_GROUPS
    canonical = bool(row[0]) and bool(row[1])
    return GroupTables(
        groups=bool(row[0]),
        canonical=canonical,
        numbers_differ=canonical and bool(row[2]),
        no_description=bool(row[3]),
        records=bool(row[4]),
        search_table=bool(row[5]),
    )


class GroupTablesCache:
    """``group_tables`` per data release. A release never changes, so its
    answer is kept; the pipeline's own tables (release None) can gain the
    groups with a migration, so that answer is asked again after ``ttl``."""

    def __init__(self, ttl: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._known: dict[str | None, tuple[float, GroupTables]] = {}

    def get(self, release: str | None, conn) -> GroupTables:
        now = self._clock()
        with self._lock:
            hit = self._known.get(release)
        if hit is not None and (release is not None or now < hit[0]):
            return hit[1]
        value = group_tables(conn)
        with self._lock:
            self._known[release] = (now + self._ttl, value)
        return value


@dataclass(frozen=True)
class Member:
    """One occurrence of a grouped unit: the unit on one map."""

    dataset_id: str
    unit_code_norm: str
    dataset: Mapping[str, Any]  # the map's citation fields (catalog.DATASET_INFO_KEYS)
    has_parquet: bool = False
    unit_column: str | None = None
    text_variant: int | None = None  # members with the same text share it (#220)


@dataclass(frozen=True)
class Group:
    id: int
    kind: str | None
    members: tuple[Member, ...]
    label_unit_id: str | None = None  # the row that names the group (#221)
    label_code_norm: str | None = None
    label_name: str | None = None

    @property
    def keys(self) -> list[Key]:
        return [(m.dataset_id, m.unit_code_norm) for m in self.members]


DATASET_KEYS = tuple(k for k in DATASET_INFO_KEYS if k != "id")


def _by_key(
    conn, sql: str, keys: Iterable[Key], column: str, *, nulls: bool = True
) -> dict[Key, Any]:
    """``column`` of ``sql``'s row for each of these occurrences that has
    one. The SQL matches any of the datasets and any of the codes, so it
    also returns rows for pairs that weren't asked for; they are left out.
    ``nulls=False`` leaves out a row whose value is null too."""
    keys = set(keys)
    if not keys:
        return {}
    rows = conn.execute(
        text(sql),
        {"ids": sorted({k[0] for k in keys}), "norms": sorted({k[1] for k in keys})},
    ).mappings()
    return {
        (r["dataset_id"], r["unit_code_norm"]): r[column]
        for r in rows
        if (r["dataset_id"], r["unit_code_norm"]) in keys and (nulls or r[column])
    }


def groups_of(conn, keys: Iterable[Key]) -> dict[Key, int]:
    """The group of each of these occurrences that has one."""
    return _by_key(conn, GROUP_OF_SQL, keys, "group_id")


def load_groups(conn, group_ids: Iterable[int]) -> dict[int, Group]:
    """These groups, with their members in ingested datasets. A group with
    fewer than two such members isn't a group here and is left out."""
    gids = sorted(set(group_ids))
    if not gids:
        return {}
    by_group: dict[int, list[Mapping]] = defaultdict(list)
    for r in conn.execute(text(MEMBERS_SQL), {"gids": gids}).mappings():
        by_group[r["group_id"]].append(r)
    out = {}
    for gid, rows in by_group.items():
        if len(rows) < 2:
            continue
        first = rows[0]
        out[gid] = Group(
            id=gid,
            kind=first["kind"],
            members=tuple(
                Member(
                    dataset_id=r["dataset_id"],
                    unit_code_norm=r["unit_code_norm"],
                    dataset={"id": r["dataset_id"], **{k: r[k] for k in DATASET_KEYS}},
                    has_parquet=r["has_parquet"],
                    unit_column=r["unit_column"],
                    text_variant=r["text_variant"],
                )
                for r in rows
            ),
            label_unit_id=first["label_unit_id"],
            label_code_norm=first["label_code_norm"],
            label_name=first["label_name"],
        )
    return out


def canonical_units(
    conn, keys: Iterable[Key], numbers_differ: bool = False
) -> dict[Key, str]:
    """The canonical row (a ``map_unit`` id) of each of these occurrences'
    text, for those that are grouped, except where the copies state
    different numbers (when the view says, ``numbers_differ``)."""
    sql = CANONICAL_SQL.format(differ=NOT_DIFFERING if numbers_differ else "")
    return _by_key(conn, sql, keys, "canonical_unit_id", nulls=False)


def canonical_descriptions(
    conn, keys: Iterable[Key], numbers_differ: bool = False
) -> dict[Key, str | None]:
    """The canonical text (#221) of each of these occurrences that's grouped,
    except where its copies state different numbers (when the view says,
    ``numbers_differ``)."""
    sql = CANONICAL_TEXT_SQL.format(differ=NOT_DIFFERING if numbers_differ else "")
    return _by_key(conn, sql, keys, "description")


@dataclass
class UnitGroups:
    """The groups some occurrences belong to, as one lookup: which group
    each occurrence is in, and those groups."""

    group_of: dict[Key, int] = field(default_factory=dict)
    groups: dict[int, Group] = field(default_factory=dict)

    def get(self, key: Key) -> Group | None:
        gid = self.group_of.get(key)
        return self.groups.get(gid) if gid is not None else None


def lookup_groups(
    conn, keys: Iterable[Key], tables: GroupTables | None = None
) -> UnitGroups:
    """``groups_of`` then ``load_groups`` for these occurrences; nothing if
    the data has no groups (``group_tables``)."""
    tables = tables if tables is not None else group_tables(conn)
    if not tables.groups:
        return UnitGroups()
    group_of = groups_of(conn, keys)
    groups = load_groups(conn, group_of.values())
    return UnitGroups({k: g for k, g in group_of.items() if g in groups}, groups)


# ------------------------------------------------------ groups as the API gives them


def member_details(conn, groups: Iterable[Group]) -> tuple[dict, dict]:
    """What ``group_dict`` needs about these groups' members: their
    datasets' feature codes (``catalog.feature_codes``) and their best rows
    (``catalog.unit_info``, with the raw code)."""
    keys = {k for g in groups for k in g.keys}
    if not keys:
        return {}, {}
    ids = sorted({k[0] for k in keys})
    return (
        feature_codes(conn, ids),
        unit_info(conn, ids, sorted({k[1] for k in keys}), extra=", unit_code_raw"),
    )


def group_dict(
    group: Group, codes: Mapping, info: Mapping, first: Key | None = None
) -> dict:
    """A group as models.UnitGroup: its members, each with the codes its
    polygons carry so a map can highlight it on every sheet. ``first``, an
    occurrence of the group, is listed first; the rest follow by title."""
    members = []
    for m in group.members:
        found = locate_unit_features(
            codes,
            m.dataset_id,
            m.unit_code_norm,
            has_parquet=m.has_parquet,
            dataset_unit_column=m.unit_column,
        )
        n = found.count if found else 0
        u = info.get((m.dataset_id, m.unit_code_norm))
        members.append(
            {
                "unit_id": u["id"] if u else None,
                "unit_code": u["unit_code_raw"] if u else None,
                "unit_code_norm": m.unit_code_norm,
                "name": u["name"] if u else None,
                "has_features": found is not None and n != 0,
                "feature_count": n,
                "feature_codes": list(found.raw_codes) if found else [],
                "text_variant": m.text_variant,
                "dataset": dict(m.dataset),
            }
        )
    if first is not None:
        members.sort(key=lambda d: (d["dataset"]["id"], d["unit_code_norm"]) != first)
    label = None
    if group.label_unit_id:
        label = {
            "unit_id": group.label_unit_id,
            "unit_code_norm": group.label_code_norm,
            "name": group.label_name,
        }
    variants = {m.text_variant for m in group.members if m.text_variant is not None}
    return {
        "id": group.id,
        "kind": group.kind,
        "member_count": len(members),
        "text_variants": max(len(variants), 1),
        "label": label,
        "members": members,
    }
