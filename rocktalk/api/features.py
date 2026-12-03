"""DuckDB SQL over the feature parquets, and what reads the answers (#101).

Each ingested dataset's polygons are one GeoParquet in S3 (``source_layer``,
``attrs`` JSON text, ``geom``). Parquets written since #101 are
Hilbert-sorted and carry a ``bbox`` covering column
(``rocktalk/ingest/feature_parquet.py``). Filtering on that column lets DuckDB skip
the row groups that can't overlap a box, but a file written before (or by
an older branch's ingester) doesn't have it, and naming a missing column is
a binder error. So every builder takes, per file, whether it has the column
(``FeatureFile.has_covering``), and ``CoveringCache`` keeps track of which
do.

The map draws polygons from pre-built vector tiles (``build_tiles.py``); the
endpoints that use these builders return counts, attributes and extents:

- ``build_report_counts_sql``: features per unit code in a box (``/report``);
- ``build_report_features_sql``: the features themselves, with geometry
  (``/report?geometry=true``);
- ``build_features_at_sql``: the features under a clicked point
  (``/features/at``);
- ``build_unit_extent_sql``: the bounding box of a unit's features
  (``/units/{id}/extent``).

Kept free of env / DB / S3 setup so tests can import it directly.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass


# What Python's str.strip() removes from the ingester's codes, that DuckDB's
# one-argument trim() (spaces only) would keep.
STRIP_CHARS = " \t\n\r\x0b\x0c\xa0"

Box = tuple[float, float, float, float]


def json_path(column: str) -> str:
    """DuckDB JSON path for a top-level key, quoted so names with dots or
    spaces ('MAP UNIT', 'GLG_SYM') work."""
    return '$."' + column.replace("\\", "\\\\").replace('"', '\\"') + '"'


def unit_code_sql(unit_column: str | None) -> tuple[str, list]:
    """DuckDB expression for a feature's unit code, as ``feature_unit_codes``
    stores it: ``attrs[unit_column]`` trimmed, a whole JSON number without
    its ``.0`` (the ingester read ``12.0`` as code ``12``), '' as NULL."""
    if not unit_column:
        return "CAST(NULL AS VARCHAR)", []
    return (
        r"nullif(regexp_replace(trim(json_extract_string(attrs, ?), ?), "
        r"'^(-?[0-9]+)\.0$', '\1'), '')",
        [json_path(unit_column), STRIP_CHARS],
    )


def sql_literal(v) -> str:
    """A SQL literal, for statements that take no parameters (COPY)."""
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def unit_keys(con, path: str, unit_column: str | None) -> list[str]:
    """The attrs keys of one parquet that hold the unit column. The ingester
    matches the column name without regard to case, and
    one-shapefile-per-unit datasets can spell it differently per layer, so
    every case variant is read, the exact name first."""
    if not unit_column:
        return []
    keys = [
        k
        for (k,) in con.execute(
            "SELECT DISTINCT unnest(json_keys(attrs)) FROM read_parquet(?)", [path]
        ).fetchall()
    ]
    want = unit_column.lower()
    return sorted(
        (k for k in keys if k.lower() == want), key=lambda k: k != unit_column
    )


def code_sql(keys: list[str]) -> str:
    """The feature's unit code, as ``unit_code_sql`` gives it, from the
    first of ``keys`` (``unit_keys``) that has a value."""
    if not keys:
        return "CAST(NULL AS VARCHAR)"
    vals = [f"json_extract_string(attrs, {sql_literal(json_path(k))})" for k in keys]
    v = vals[0] if len(vals) == 1 else f"coalesce({', '.join(vals)})"
    return (
        rf"nullif(regexp_replace(trim({v}, {sql_literal(STRIP_CHARS)}), "
        rf"'^(-?[0-9]+)\.0$', '\1'), '')"
    )


def intersects_sql(box: Box, has_covering: bool) -> tuple[str, list]:
    """WHERE terms for features intersecting ``box``. With the covering
    column, its four comparisons go first: DuckDB pushes them into the scan
    and skips row groups whose statistics rule them out."""
    minx, miny, maxx, maxy = box
    sql, params = "", []
    if has_covering:
        sql = "bbox.xmin <= ? AND bbox.xmax >= ? AND bbox.ymin <= ? AND bbox.ymax >= ? AND "
        params = [maxx, minx, maxy, miny]
    return sql + "ST_Intersects(geom, ST_MakeEnvelope(?, ?, ?, ?))", params + [
        minx,
        miny,
        maxx,
        maxy,
    ]


@dataclass(frozen=True)
class FeatureFile:
    """One dataset's parquet, as a query reads it."""

    url: str
    unit_column: str | None = None
    has_covering: bool = True


def union_all(branches: list[tuple[str, list]]) -> tuple[str, list]:
    """Per-file ``(sql, params)`` branches joined with UNION ALL."""
    sql = "\nUNION ALL\n".join(s for s, _ in branches)
    return sql, [p for _, ps in branches for p in ps]


def build_report_counts_sql(files: Sequence[FeatureFile], box: Box) -> tuple[str, list]:
    """Rows ``(url, unit_code, n)``: how many features of each file
    intersect ``box``, by unit code. A file without a unit column gives
    one row with a NULL code."""
    branches = []
    for f in files:
        code, code_params = unit_code_sql(f.unit_column)
        where, where_params = intersects_sql(box, f.has_covering)
        branches.append(
            (
                f"""
SELECT ? AS url, code, n FROM (
    SELECT {code} AS code, count(*) AS n
      FROM read_parquet(?)
     WHERE {where}
     GROUP BY 1)""",
                [f.url, *code_params, f.url, *where_params],
            )
        )
    return union_all(branches)


def build_report_features_sql(
    files: Sequence[FeatureFile], box: Box
) -> tuple[str, list]:
    """Rows ``(url, source_layer, attrs, geom_json)`` for every feature of
    each file that intersects ``box``."""
    branches = []
    for f in files:
        where, where_params = intersects_sql(box, f.has_covering)
        branches.append(
            (
                f"""
SELECT ? AS url, source_layer, attrs, ST_AsGeoJSON(geom) AS geom_json
  FROM read_parquet(?)
 WHERE {where}""",
                [f.url, f.url, *where_params],
            )
        )
    return union_all(branches)


def build_features_at_sql(
    files: Sequence[FeatureFile], lon: float, lat: float, tolerance: float
) -> tuple[str, list]:
    """Rows ``(url, source_layer, attrs, unit_code, distance)`` for the
    features of each file within ``tolerance`` degrees of the point.
    ``nearest_per_file`` keeps each file's closest."""
    box = (lon - tolerance, lat - tolerance, lon + tolerance, lat + tolerance)
    branches = []
    for f in files:
        code, code_params = unit_code_sql(f.unit_column)
        sql, params = "", []
        if f.has_covering:
            sql = "bbox.xmin <= ? AND bbox.xmax >= ? AND bbox.ymin <= ? AND bbox.ymax >= ? AND "
            params = [box[2], box[0], box[3], box[1]]
        branches.append(
            (
                f"""
SELECT ? AS url, source_layer, attrs, {code} AS unit_code,
       ST_Distance(geom, ST_Point(?, ?)) AS distance
  FROM read_parquet(?)
 WHERE {sql}ST_DWithin(geom, ST_Point(?, ?), ?)""",
                [f.url, *code_params, lon, lat, f.url, *params, lon, lat, tolerance],
            )
        )
    return union_all(branches)


def nearest_per_file(rows: Iterable[tuple], limit: int) -> dict[str, list[tuple]]:
    """``build_features_at_sql`` rows -> {url: its rows at the smallest
    distance}, at most ``limit`` per file. A point inside a polygon is at
    distance 0, so a click inside one polygon doesn't also list the
    neighbours within the tolerance; a click just outside every polygon
    (the tiles are simplified) gets the nearest."""
    by_url: dict[str, list[tuple]] = {}
    for r in rows:
        by_url.setdefault(r[0], []).append(r)
    out = {}
    for url, rs in by_url.items():
        best = min(r[-1] for r in rs)
        out[url] = [r for r in rs if r[-1] <= best + 1e-12][:limit]
    return out


def _codes_with_float_forms(raw_codes: Iterable[str]) -> list[str]:
    values = set()
    for c in raw_codes:
        values.add(c)
        if re.fullmatch(r"-?\d+", c):
            values.add(c + ".0")
    return sorted(values)


def unit_filter_sql(unit_column: str, raw_codes: Iterable[str]) -> tuple[str, list]:
    """WHERE term for the features whose ``attrs[unit_column]`` is one of
    ``raw_codes``. Values compare the way the ingester read them into
    feature_unit_codes: trimmed, and with a whole number as an integer (it
    stored a JSON ``12.0`` as code ``12``, which DuckDB reads back as
    '12.0')."""
    return (
        "list_contains(?, trim(json_extract_string(attrs, ?), ?))",
        [_codes_with_float_forms(raw_codes), json_path(unit_column), STRIP_CHARS],
    )


def build_unit_extent_sql(f: FeatureFile, raw_codes: Iterable[str]) -> tuple[str, list]:
    """One row ``(n, xmin, ymin, xmax, ymax)``: how many features carry
    one of ``raw_codes`` and their extent. Reads the covering column when the
    file has it, so DuckDB never decodes a geometry."""
    where, params = unit_filter_sql(f.unit_column or "", raw_codes)
    if f.has_covering:
        agg = "min(bbox.xmin), min(bbox.ymin), max(bbox.xmax), max(bbox.ymax)"
    else:
        agg = "min(ST_XMin(geom)), min(ST_YMin(geom)), max(ST_XMax(geom)), max(ST_YMax(geom))"
    return (
        f"SELECT count(*), {agg}\n  FROM read_parquet(?)\n WHERE {where}",
        [f.url, *params],
    )


# ------------------------------------------------- which files have a covering


def missing_covering(exc: Exception) -> bool:
    """Whether a DuckDB error is a query naming ``bbox`` in a file that has
    no such column: "Referenced table "bbox" not found"."""
    return type(exc).__name__ == "BinderException" and '"bbox"' in str(exc)


PROBE_SQL = "SELECT DISTINCT file_name FROM parquet_schema(?) WHERE name = 'bbox'"


class CoveringCache:
    """Which feature parquets have the ``bbox`` covering column.

    A file not looked at yet is assumed to have it, since every parquet
    written or rewritten since #101 does. When a query fails because one
    doesn't (``missing_covering``), ``probe`` reads the footers of the
    query's files and records the answer. A file can be replaced by a
    re-ingest, so answers expire after ``ttl`` seconds.
    """

    def __init__(
        self,
        ttl: float = 600,
        clock: Callable[[], float] = time.monotonic,
        max_entries: int = 50_000,
    ):
        self.ttl = ttl
        self.clock = clock
        self.max_entries = max_entries
        self._known: dict[str, tuple[bool, float]] = {}
        self._lock = threading.Lock()

    def get(self, url: str) -> bool:
        with self._lock:
            hit = self._known.get(url)
        if hit is None or self.clock() - hit[1] > self.ttl:
            return True
        return hit[0]

    def set(self, url: str, has_covering: bool) -> None:
        with self._lock:
            if len(self._known) >= self.max_entries:
                self._known.clear()
            self._known[url] = (has_covering, self.clock())

    def probe(
        self, urls: Sequence[str], query: Callable[[str, list], list[tuple]]
    ) -> None:
        """Record which of ``urls`` have the column, from one footer read
        each (``query`` runs DuckDB SQL)."""
        covered = {r[0] for r in query(PROBE_SQL, [list(urls)])}
        for u in urls:
            self.set(u, u in covered)


def query_feature_files(
    files: Sequence[FeatureFile],
    build: Callable[[list[FeatureFile]], tuple[str, list]],
    query: Callable[[str, list], list[tuple]],
    cache: CoveringCache,
) -> list[tuple]:
    """Run ``build(files)`` with each file's covering as ``cache`` knows it.
    If a file turns out not to have the column, probe them all and run it
    once more."""
    if not files:
        return []

    def with_cache(fs):
        return [FeatureFile(f.url, f.unit_column, cache.get(f.url)) for f in fs]

    current = with_cache(files)
    try:
        return query(*build(current))
    except Exception as e:
        if not missing_covering(e):
            raise
    cache.probe([f.url for f in files], query)
    return query(*build(with_cache(files)))
