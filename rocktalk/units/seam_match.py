"""Seam matching (#223): which map units continue across a shared sheet edge.

Text can't always tell a reused unit code from a unit that continues onto the
next sheet (AZGS ``Qo``, #219), and it says nothing about codes with no
description row (#224). Geometry can: where two neighbouring sheets from one
publisher meet, a unit that continues has polygons on both sides of the edge
at the same places. For every pair of touching sheets this records which unit
on one side faces which unit on the other, and for how much of each unit's
edge.

**Pairs.** Same publisher, both ingested with a unit column, bboxes within
``TOUCH_GAP_DEG`` of each other but not overlapping by more than
``OVERLAP_DEG`` on both axes: #219's "touch" (2,159 pairs on 2026-11-23).
Overlapping pairs are skipped: they are mostly compilations over their source
quads, whose polygons cover the same ground instead of meeting at an edge.

**Method, per pair:**

1. *The band.* The rectangle where the two bboxes meet, widened by
   ``BAND_TOLERANCES`` tolerances on every side. Each sheet's polygons are read
   from its parquet with DuckDB (the bbox covering column skips row groups) and
   clipped to it.
2. *The seam.* A sheet's seam edge is the part of its footprint's outline that
   lies within the tolerance of the other sheet's polygons: the boundary of its
   polygons, minus contacts between two of its own polygons and minus the cut
   along the band. So the footprints decide where the sheets meet, not the
   bboxes, which are only approximate.
3. *Matching.* The seam edge is cut into pieces of a quarter tolerance. Each
   piece belongs to the polygon it bounds and faces the other sheet's nearest
   polygon. Lengths are metres, in a transverse Mercator centred on the band.
4. *Per (code_a, code_b)*: ``share_a`` is the fraction of code_a's seam edge
   on sheet A that faces code_b on sheet B, ``share_b`` the same from B's side,
   ``edge_a_m`` / ``edge_b_m`` the two denominators, and ``shared_length_m``
   the mean of the length measured on each side. Codes are ``unit_code_norm``
   (through ``feature_unit_codes``). Polygons without a code count toward the
   edges but get no rows.

The tolerance is ``TOLERANCE_MM`` map millimetres at the coarser of the two
scales (24 m at 1:24,000, 100 m at 1:100,000), kept between
``MIN_TOLERANCE_M`` and ``MAX_TOLERANCE_M``. Some neighbours' outlines run
side by side a steady distance apart instead (Colorado GS Cheyenne Mountain
and Fountain, 48 m: likely a datum shift in one): if the sheets don't meet
within the tolerance, the median gap between their outlines, up to
``MAX_OFFSET_M``, is added to it and they are matched again. ``offset_m``
records that gap for every pair; a large one points at a sheet drawn in the
wrong place.

**Reading the evidence** (``classify``, used by ``evaluate`` and ``report``):

- same code, both sides reach the seam and face each other (``continues``):
  ``same_unit`` evidence for #220 and #224;
- same code, both reach the seam but face other units (``breaks``): evidence
  against;
- different codes facing each other along most of both edges: a candidate
  cross-sheet code mapping (``review`` lists them, by publisher).

Results go to ``seam_pair`` and ``seam_match`` (migrations/028_seam_match.sql),
and ``seam_match_directed`` reads them in both directions. A rerun computes the
pairs not computed yet, or whose sheets were re-ingested since (``--redo``: all
in scope).

Run:
    uv run python rocktalk/units/seam_match.py run --publisher '%Colorado%'
    uv run python rocktalk/units/seam_match.py run --dataset-id <uuid> [--dataset-id ...] [--between]
    uv run python rocktalk/units/seam_match.py run --dry-run --csv review/seam_match.csv
    uv run python rocktalk/units/seam_match.py report [--matches-csv review/seam_match.csv]
    uv run python rocktalk/units/seam_match.py review --out review/seam_review.csv
    uv run python rocktalk/units/seam_match.py evaluate
    uv run python rocktalk/units/group_units.py evaluate --scored-out review/group_scored.csv   # #220
    uv run python rocktalk/units/seam_match.py evaluate --labels rocktalk/units/unit_group_labels.csv \\
        --scored review/group_scored.csv

``report``, ``review`` and ``evaluate`` read the seam tables, or a dry run's
CSVs with ``--matches-csv``. ``evaluate`` without labels crosses the seam
evidence with #219's text-similarity bands; with a labelled sample (#220) it
gives precision and recall.

A corpus-wide run reads the parquet of every touching sheet (about 2,000
files): run it on the batch runner, where S3 reads are free::

    uv run python rocktalk/ops/batch_run.py submit --name seam -- python rocktalk/units/seam_match.py run
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import os
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np
import shapely

if __package__ in (
    None,
    "",
):  # run as rocktalk/units/seam_match.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.catalog import scale_denominator
from api.features import (
    code_sql,
    intersects_sql,
    missing_covering,
    sql_literal,
    unit_keys,
)
from units.unit_codes import fold_unit_code, normalize_unit_code

log = logging.getLogger("seam_match")

METHOD_VERSION = 1
REVIEW_DIR = Path(__file__).resolve().parents[2] / "review"

# Neighbouring sheets, as #219 counts them.
TOUCH_GAP_DEG = 0.01  # bboxes at most this far apart
OVERLAP_DEG = 0.05  # overlapping by more than this on both axes: 'overlaps'

DEFAULT_SCALE = 100_000  # a pair that states no scale (build_tiles.DEFAULT_SCALE)
TOLERANCE_MM = 1.0  # map millimetres at the coarser scale
MIN_TOLERANCE_M = 10.0
MAX_TOLERANCE_M = 250.0
BAND_TOLERANCES = 3  # how far the band reaches past where the bboxes meet
PIECES_PER_TOLERANCE = 4  # seam pieces per tolerance of edge
INTERNAL_M = 0.5  # a piece this close to another polygon of its own sheet is a contact
MAX_OFFSET_M = 200.0  # sheets whose outlines run this far apart, steadily, still meet
MIN_SHARED_TOLERANCES = (
    0.5  # (code_a, code_b) rows shorter than this are junction noise, dropped
)
# A seam shorter than this on either side isn't one: sheets that meet only at
# a corner still measure up to a tolerance of each one's edge running away
# from the other. Such a pair keeps its seam lengths but gets no matches.
MIN_SEAM_TOLERANCES = 10
EDGE_EPS_DEG = 1e-9  # a piece on the band's cut

POLYGON_TYPES = ("POLYGON", "MULTIPOLYGON")
M_PER_DEG = 111_320.0

# classify(): what counts as a unit reaching the seam, and as continuing.
REACH_TOLERANCES = 2.0  # a unit's seam edge must be at least this long, on each side
BREAKS_REACH_TOLERANCES = (
    10.0  # ... and this long for 'breaks': a formation shifted a few
)
# hundred metres between two quads is a mismatch, not a new unit
CONTINUES_SHARE = 0.5  # ... and face the same code along this much of it (either side)
BREAKS_SHARE = 0.2  # ... facing it along less than this on both sides: 'breaks' (AZGS Qy2, DGM-114/130: 2% and 13%)
REVIEW_SHARE = 0.5  # review: different codes facing along this much of both edges


Box = tuple[float, float, float, float]


# ------------------------------------------------------------------ the pairs


@dataclass(frozen=True)
class Sheet:
    """One ingested dataset, as seam matching reads it."""

    id: str
    publisher: str
    title: str | None
    s3_key: str
    unit_column: str
    scale: int | None
    bbox: Box
    ingested_at: datetime | None = None


def relation(a: Box, b: Box) -> str | None:
    """'touches', 'overlaps', or None (not neighbours) for two bboxes."""
    gap_x = max(a[0], b[0]) - min(a[2], b[2])
    gap_y = max(a[1], b[1]) - min(a[3], b[3])
    if gap_x > TOUCH_GAP_DEG or gap_y > TOUCH_GAP_DEG:
        return None
    if gap_x < -OVERLAP_DEG and gap_y < -OVERLAP_DEG:
        return "overlaps"
    return "touches"


def touching_pairs(sheets: list[Sheet]) -> list[tuple[Sheet, Sheet]]:
    """Every pair of touching sheets from one publisher, ``a.id < b.id``."""
    by_publisher: dict[str, list[Sheet]] = defaultdict(list)
    for s in sheets:
        if s.publisher:
            by_publisher[s.publisher].append(s)
    out = []
    for group in by_publisher.values():
        group.sort(key=lambda s: s.id)
        for i, a in enumerate(group):
            for b in group[i + 1 :]:
                if relation(a.bbox, b.bbox) == "touches":
                    out.append((a, b))
    return out


def tolerance_m(scale_a: int | None, scale_b: int | None) -> float:
    """``TOLERANCE_MM`` at the coarser of two scales, in metres."""
    known = [s for s in (scale_a, scale_b) if s]
    scale = max(known) if known else DEFAULT_SCALE
    return min(MAX_TOLERANCE_M, max(MIN_TOLERANCE_M, scale * TOLERANCE_MM / 1000))


def band(a: Box, b: Box, width_m: float) -> Box:
    """Where two bboxes meet (their overlap, or the gap between them),
    widened by ``width_m`` on every side."""
    x0, x1 = sorted((max(a[0], b[0]), min(a[2], b[2])))
    y0, y1 = sorted((max(a[1], b[1]), min(a[3], b[3])))
    dy = width_m / M_PER_DEG
    dx = width_m / (M_PER_DEG * max(math.cos(math.radians((y0 + y1) / 2)), 0.01))
    return (x0 - dx, y0 - dy, x1 + dx, y1 + dy)


def edge_length_m(a: Box, b: Box) -> float:
    """How long the two bboxes' shared edge is, in metres: the longer side
    of where they meet. What a seam would measure if both sheets reached
    their bboxes' edges."""
    x0, x1 = sorted((max(a[0], b[0]), min(a[2], b[2])))
    y0, y1 = sorted((max(a[1], b[1]), min(a[3], b[3])))
    lat = math.radians((y0 + y1) / 2)
    return max((x1 - x0) * M_PER_DEG * math.cos(lat), (y1 - y0) * M_PER_DEG)


def meets(seam_length_a_m: float, seam_length_b_m: float, tol_m: float) -> bool:
    """Whether two sheets' footprints share an edge, not just a corner."""
    return min(seam_length_a_m, seam_length_b_m) >= MIN_SEAM_TOLERANCES * tol_m


# ------------------------------------------------------------- the geometry


def local_metres(rect: Box):
    """A function (N, 2) lon/lat -> (N, 2) metres, in a transverse Mercator
    centred on ``rect``."""
    from pyproj import Transformer

    lon0, lat0 = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    t = Transformer.from_crs(
        "EPSG:4326",
        f"+proj=tmerc +lat_0={lat0!r} +lon_0={lon0!r} +k=1 +x_0=0 +y_0=0 "
        "+ellps=WGS84 +units=m +no_defs",
        always_xy=True,
    )

    def project(coords: np.ndarray) -> np.ndarray:
        x, y = t.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    return project


def _polygonal(geoms: np.ndarray) -> np.ndarray:
    """Only the polygons of each geometry (clipping can leave lines and
    points in a collection); empty where there are none."""
    out = geoms.copy()
    types = shapely.get_type_id(out)
    for i in np.flatnonzero(~np.isin(types, (3, 6))):  # not Polygon / MultiPolygon
        parts = [
            p for p in shapely.get_parts(out[i]) if shapely.get_type_id(p) in (3, 6)
        ]
        out[i] = shapely.union_all(parts) if parts else shapely.Polygon()
    return out


@dataclass
class Side:
    """One sheet's polygons in the band, and its boundary cut into pieces."""

    codes: list[str | None]  # per polygon
    polys_m: np.ndarray  # clipped polygons, in metres
    piece_poly: np.ndarray  # per piece: the polygon it bounds
    mid: np.ndarray  # per piece: its midpoint, (n, 2) metres
    length: np.ndarray  # per piece: metres


def prepare(
    codes: list[str | None], polys: np.ndarray, rect: Box, step_m: float, project
) -> Side:
    """Clip ``polys`` (lon/lat) to ``rect`` and cut their boundaries into
    pieces of at most ``step_m``, leaving out the cut along ``rect``."""
    clipped = _polygonal(shapely.clip_by_rect(np.asarray(polys, dtype=object), *rect))
    keep = ~shapely.is_empty(clipped)
    clipped = clipped[keep]
    codes = [c for c, k in zip(codes, keep) if k]
    if not len(clipped):
        return Side([], clipped, np.empty(0, int), np.empty((0, 2)), np.empty(0))
    # Densified in degrees before projecting, so the band's cut stays on the
    # band's edges and long straight edges follow the projection's curvature.
    clipped = shapely.segmentize(clipped, step_m / M_PER_DEG)
    rings, ring_poly = shapely.get_parts(shapely.boundary(clipped), return_index=True)
    coords, ring = shapely.get_coordinates(rings, return_index=True)
    same = ring[1:] == ring[:-1]
    p0, p1 = coords[:-1][same], coords[1:][same]
    piece_poly = ring_poly[ring[:-1][same]]

    x0, y0, x1, y1 = rect

    def on(v, c):
        return np.abs(v - c) <= EDGE_EPS_DEG

    cut = (
        (on(p0[:, 0], x0) & on(p1[:, 0], x0))
        | (on(p0[:, 0], x1) & on(p1[:, 0], x1))
        | (on(p0[:, 1], y0) & on(p1[:, 1], y0))
        | (on(p0[:, 1], y1) & on(p1[:, 1], y1))
    )
    p0, p1, piece_poly = p0[~cut], p1[~cut], piece_poly[~cut]
    q0, q1 = project(p0), project(p1)
    return Side(
        codes=codes,
        polys_m=shapely.transform(clipped, project),
        piece_poly=piece_poly,
        mid=(q0 + q1) / 2,
        length=np.hypot(*(q1 - q0).T),
    )


def outline_pieces(side: Side) -> np.ndarray:
    """``side``'s pieces on the outline of its footprint: not shared with
    another of its own polygons (a contact between two units)."""
    n = len(side.length)
    if not n:
        return np.empty(0, int)
    # The pieces are indexed and the polygons query them, not the other way
    # round: shapely prepares the query geometries, and a prepared polygon
    # answers fast even with 60,000 vertices (82 s -> 1.4 s on AZGS's
    # Florence SE / North Butte pair).
    poly, piece = shapely.STRtree(shapely.points(side.mid)).query(
        side.polys_m, predicate="dwithin", distance=INTERNAL_M
    )
    internal = np.zeros(n, bool)
    internal[piece[poly != side.piece_poly[piece]]] = True
    return np.flatnonzero(~internal)


def facing(
    own: Side, outline: np.ndarray, other: Side, max_m: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Of ``own``'s ``outline`` pieces, those within ``max_m`` of one of
    ``other``'s polygons: the pieces, the polygon each faces, the distance."""
    if not len(outline) or not len(other.polys_m):
        return np.empty(0, int), np.empty(0, int), np.empty(0)
    (found, near), dist = shapely.STRtree(other.polys_m).query_nearest(
        shapely.points(own.mid[outline]),
        max_distance=max_m,
        return_distance=True,
        all_matches=False,
    )
    return outline[found], near, dist


@dataclass
class SeamMatch:
    code_a: str
    code_b: str
    shared_length_m: float
    share_a: float
    share_b: float
    edge_a_m: float
    edge_b_m: float


@dataclass
class SeamResult:
    tolerance_m: float
    offset_m: float | None = None  # median gap between the two outlines along the seam
    seam_length_a_m: float = 0.0
    seam_length_b_m: float = 0.0
    polygons_a: int = 0
    polygons_b: int = 0
    matches: list[SeamMatch] = field(default_factory=list)


def _faced(own: Side, other: Side, pieces: np.ndarray, near: np.ndarray):
    """{(own code, other code): length} and {own code: seam edge length}."""
    faced: dict[tuple, float] = defaultdict(float)
    edge: dict = defaultdict(float)
    for poly, o, length in zip(
        own.piece_poly[pieces].tolist(), near.tolist(), own.length[pieces].tolist()
    ):
        c = own.codes[poly]
        faced[(c, other.codes[o])] += length
        edge[c] += length
    return faced, edge


def _offset(dist_a: np.ndarray, dist_b: np.ndarray) -> float | None:
    d = np.concatenate([dist_a, dist_b])
    return round(float(np.median(d)), 1) if len(d) else None


def match_sheets(
    codes_a: list[str | None],
    polys_a,
    codes_b: list[str | None],
    polys_b,
    rect: Box,
    tol_m: float,
    max_offset_m: float = 0.0,
) -> SeamResult:
    """Seam matches between two sheets' polygons (lon/lat) in ``rect``.

    Sheets whose outlines don't meet within ``tol_m`` but run parallel at a
    steady distance (a datum shift, a sheet drawn a little off) are matched
    again with that distance added to the tolerance, if it is at most
    ``max_offset_m``. ``tolerance_m`` in the result is the one used."""
    project = local_metres(rect)
    step = tol_m / PIECES_PER_TOLERANCE
    a = prepare(codes_a, polys_a, rect, step, project)
    b = prepare(codes_b, polys_b, rect, step, project)
    out_a, out_b = outline_pieces(a), outline_pieces(b)
    res = SeamResult(
        tolerance_m=tol_m, polygons_a=len(a.codes), polygons_b=len(b.codes)
    )
    pa, nb, da = facing(a, out_a, b, tol_m)
    pb, na, db = facing(b, out_b, a, tol_m)
    res.offset_m = _offset(da, db)
    if (
        not meets(float(a.length[pa].sum()), float(b.length[pb].sum()), tol_m)
        and max_offset_m > 0
    ):
        # How far apart the outlines run, where they come within the limit.
        _, _, wa = facing(a, out_a, b, tol_m + max_offset_m)
        _, _, wb = facing(b, out_b, a, tol_m + max_offset_m)
        gap = _offset(wa, wb)
        if gap is not None and gap > 0:
            wider = tol_m + gap
            qa, mb, ea = facing(a, out_a, b, wider)
            qb, ma, eb = facing(b, out_b, a, wider)
            if meets(float(a.length[qa].sum()), float(b.length[qb].sum()), wider):
                tol_m, (pa, nb, da), (pb, na, db) = wider, (qa, mb, ea), (qb, ma, eb)
                res.tolerance_m, res.offset_m = round(wider, 1), _offset(da, db)
    res.seam_length_a_m = float(a.length[pa].sum())
    res.seam_length_b_m = float(b.length[pb].sum())
    if not meets(res.seam_length_a_m, res.seam_length_b_m, tol_m):
        return res
    faced_a, edge_a = _faced(a, b, pa, nb)
    faced_b_rev, edge_b = _faced(b, a, pb, na)
    faced_b = {(ca, cb): v for (cb, ca), v in faced_b_rev.items()}
    for ca, cb in sorted(
        set(faced_a) | set(faced_b), key=lambda k: (str(k[0]), str(k[1]))
    ):
        if ca is None or cb is None:
            continue
        la, lb = faced_a.get((ca, cb), 0.0), faced_b.get((ca, cb), 0.0)
        shared = (la + lb) / 2
        if shared < MIN_SHARED_TOLERANCES * tol_m:
            continue
        res.matches.append(
            SeamMatch(
                code_a=ca,
                code_b=cb,
                shared_length_m=round(shared, 1),
                share_a=round(min(1.0, la / edge_a[ca]), 4) if edge_a.get(ca) else 0.0,
                share_b=round(min(1.0, lb / edge_b[cb]), 4) if edge_b.get(cb) else 0.0,
                edge_a_m=round(edge_a.get(ca, 0.0), 1),
                edge_b_m=round(edge_b.get(cb, 0.0), 1),
            )
        )
    return res


# ------------------------------------------------------------- the parquets


def read_polygons(
    con, path: str, keys: list[str], rect: Box, raw_to_norm: dict[str, str]
) -> tuple[list[str | None], np.ndarray]:
    """One sheet's polygons that intersect ``rect``, with their
    ``unit_code_norm``: ``feature_unit_codes``' for the raw code, else the
    normaliser's."""
    import duckdb

    code = code_sql(keys)
    types = ", ".join(sql_literal(t) for t in POLYGON_TYPES)
    rows = None
    for has_covering in (True, False):
        where, params = intersects_sql(rect, has_covering)
        try:
            rows = con.execute(
                f"""
                SELECT {code} AS code, ST_AsWKB(geom) AS wkb
                  FROM read_parquet(?)
                 WHERE geom IS NOT NULL AND {where}
                   AND ST_GeometryType(geom)::VARCHAR IN ({types})""",
                [path, *params],
            ).fetchall()
            break
        except duckdb.Error as e:
            if not (has_covering and missing_covering(e)):
                raise
    codes, wkbs = [], []
    for raw, wkb in rows:
        codes.append(
            None if raw is None else raw_to_norm.get(raw) or normalize_unit_code(raw)
        )
        wkbs.append(bytes(wkb))
    geoms = shapely.from_wkb(wkbs) if wkbs else np.empty(0, dtype=object)
    return codes, shapely.force_2d(geoms)


@dataclass
class PairResult:
    a: Sheet
    b: Sheet
    result: SeamResult | None = None
    error: str | None = None
    seconds: float = 0.0

    @property
    def same_scale(self) -> bool | None:
        if not (self.a.scale and self.b.scale):
            return None
        return self.a.scale == self.b.scale


class Reader:
    """Reads sheets' polygons for many pairs: DuckDB connections per thread,
    each parquet's unit keys found once."""

    def __init__(
        self,
        paths: dict[str, Path],
        codes: dict[str, dict[str, str]],
        memory_limit: str = "1GB",
    ):
        self.paths, self.codes, self.memory_limit = paths, codes, memory_limit
        self._local = threading.local()
        self._keys: dict[str, list[str]] = {}

    def con(self):
        con = getattr(self._local, "con", None)
        if con is None:
            import duckdb

            con = duckdb.connect(
                config={"memory_limit": self.memory_limit, "threads": 1}
            )
            con.execute("LOAD spatial")
            self._local.con = con
        return con

    def polygons(self, s: Sheet, rect: Box):
        path = str(self.paths[s.id])
        if s.id not in self._keys:
            self._keys[s.id] = unit_keys(self.con(), path, s.unit_column)
        return read_polygons(
            self.con(), path, self._keys[s.id], rect, self.codes.get(s.id, {})
        )


def process_pair(a: Sheet, b: Sheet, reader: Reader) -> PairResult:
    t0 = time.monotonic()
    out = PairResult(a, b)
    try:
        tol = tolerance_m(a.scale, b.scale)
        rect = band(a.bbox, b.bbox, BAND_TOLERANCES * tol + MAX_OFFSET_M)
        codes_a, polys_a = reader.polygons(a, rect)
        codes_b, polys_b = reader.polygons(b, rect)
        out.result = match_sheets(
            codes_a, polys_a, codes_b, polys_b, rect, tol, MAX_OFFSET_M
        )
    except Exception as e:
        out.error = f"{type(e).__name__}: {e}"
    out.seconds = time.monotonic() - t0
    return out


# ---------------------------------------------------------------- database


def _engine():
    from dotenv import load_dotenv
    from sqlalchemy import create_engine

    load_dotenv()
    conn = os.getenv("CONNECTION_STRING")
    if not conn:
        raise SystemExit("CONNECTION_STRING env var is required")
    return create_engine(conn)


SHEETS_SQL = """
SELECT id::text AS id, publisher, title, s3_feature_key, unit_column, map_scale,
       bbox_minx, bbox_miny, bbox_maxx, bbox_maxy, ingested_at
  FROM dataset
 WHERE status = 'ingested' AND s3_feature_key IS NOT NULL AND coalesce(feature_count, 0) > 0
   AND bbox_minx IS NOT NULL AND publisher IS NOT NULL AND nullif(unit_column, '') IS NOT NULL
   {where}
"""


def load_sheets(conn, publisher: str | None = None) -> list[Sheet]:
    from sqlalchemy import text

    where, params = "", {}
    if publisher:
        where, params = "AND publisher ILIKE :publisher", {"publisher": publisher}
    return [
        Sheet(
            id=r["id"],
            publisher=r["publisher"],
            title=r["title"],
            s3_key=r["s3_feature_key"],
            unit_column=r["unit_column"],
            scale=scale_denominator(r["map_scale"], r["title"]),
            bbox=(r["bbox_minx"], r["bbox_miny"], r["bbox_maxx"], r["bbox_maxy"]),
            ingested_at=r["ingested_at"],
        )
        for r in conn.execute(text(SHEETS_SQL.format(where=where)), params).mappings()
    ]


def load_feature_codes(conn, dataset_ids: list[str]) -> dict[str, dict[str, str]]:
    """{dataset_id: {unit_code_raw: unit_code_norm}} from feature_unit_codes."""
    from sqlalchemy import text

    out: dict[str, dict[str, str]] = defaultdict(dict)
    for i in range(0, len(dataset_ids), 500):
        for r in conn.execute(
            text("""
            SELECT dataset_id::text AS d, unit_code_raw, unit_code_norm FROM feature_unit_codes
             WHERE dataset_id = ANY(CAST(:ids AS uuid[]))"""),
            {"ids": dataset_ids[i : i + 500]},
        ):
            out[r.d][r.unit_code_raw] = r.unit_code_norm
    return out


def tables_exist(conn) -> bool:
    from sqlalchemy import text

    return conn.execute(
        text(
            "SELECT to_regclass('seam_match') IS NOT NULL "
            "AND to_regclass('seam_pair') IS NOT NULL"
        )
    ).scalar()


def computed_pairs(conn) -> dict[tuple[str, str], tuple[datetime, int]]:
    from sqlalchemy import text

    return {
        (r.a, r.b): (r.computed_at, r.method_version)
        for r in conn.execute(
            text(
                "SELECT dataset_a::text AS a, dataset_b::text AS b, computed_at, method_version "
                "FROM seam_pair"
            )
        )
    }


def is_stale(a: Sheet, b: Sheet, computed: tuple[datetime, int] | None) -> bool:
    """Whether a pair needs (re)computing: never computed, computed by an
    older method, or either sheet re-ingested since."""
    if computed is None:
        return True
    at, version = computed
    if version != METHOD_VERSION:
        return True
    return any(s.ingested_at is not None and s.ingested_at > at for s in (a, b))


def write_pairs(conn, results: list[PairResult]) -> None:
    """Replace these pairs' rows in seam_pair / seam_match. ``computed_at``
    is UTC, like ``dataset.ingested_at``, which ``is_stale`` compares it to."""
    from sqlalchemy import text

    for r in results:
        res = r.result
        key = {"a": r.a.id, "b": r.b.id}
        conn.execute(
            text("DELETE FROM seam_pair WHERE dataset_a = :a AND dataset_b = :b"), key
        )
        conn.execute(
            text("""
            INSERT INTO seam_pair (dataset_a, dataset_b, publisher, scale_a, scale_b, tolerance_m,
                                   offset_m, edge_length_m, seam_length_a_m, seam_length_b_m,
                                   method_version, computed_at)
            VALUES (:a, :b, :publisher, :scale_a, :scale_b, :tol, :offset, :edge, :la, :lb, :v,
                    timezone('UTC', now()))"""),
            {
                **key,
                "publisher": r.a.publisher,
                "scale_a": r.a.scale,
                "scale_b": r.b.scale,
                "tol": res.tolerance_m,
                "offset": res.offset_m,
                "edge": round(edge_length_m(r.a.bbox, r.b.bbox), 1),
                "la": round(res.seam_length_a_m, 1),
                "lb": round(res.seam_length_b_m, 1),
                "v": METHOD_VERSION,
            },
        )
        if res.matches:
            conn.execute(
                text("""
                INSERT INTO seam_match (dataset_a, code_a, dataset_b, code_b, shared_length_m,
                                        share_a, share_b, edge_a_m, edge_b_m)
                VALUES (:a, :code_a, :b, :code_b, :shared_length_m, :share_a, :share_b,
                        :edge_a_m, :edge_b_m)"""),
                [{**key, **asdict(m)} for m in res.matches],
            )


# --------------------------------------------------------------------- csv

PAIR_COLUMNS = (
    "publisher",
    "dataset_a",
    "title_a",
    "dataset_b",
    "title_b",
    "scale_a",
    "scale_b",
    "tolerance_m",
    "offset_m",
    "edge_length_m",
    "seam_length_a_m",
    "seam_length_b_m",
    "polygons_a",
    "polygons_b",
    "matches",
    "error",
    "seconds",
)
MATCH_COLUMNS = (
    "publisher",
    "dataset_a",
    "title_a",
    "code_a",
    "dataset_b",
    "title_b",
    "code_b",
    "same_code",
    "shared_length_m",
    "share_a",
    "share_b",
    "edge_a_m",
    "edge_b_m",
    "tolerance_m",
    "same_scale",
)


def pair_row(r: PairResult) -> dict:
    res = r.result
    return {
        "publisher": r.a.publisher,
        "dataset_a": r.a.id,
        "title_a": r.a.title,
        "dataset_b": r.b.id,
        "title_b": r.b.title,
        "scale_a": r.a.scale,
        "scale_b": r.b.scale,
        "tolerance_m": res.tolerance_m if res else None,
        "offset_m": res.offset_m if res else None,
        "edge_length_m": round(edge_length_m(r.a.bbox, r.b.bbox), 1),
        "seam_length_a_m": round(res.seam_length_a_m, 1) if res else None,
        "seam_length_b_m": round(res.seam_length_b_m, 1) if res else None,
        "polygons_a": res.polygons_a if res else None,
        "polygons_b": res.polygons_b if res else None,
        "matches": len(res.matches) if res else None,
        "error": r.error,
        "seconds": round(r.seconds, 2),
    }


def match_rows(r: PairResult) -> list[dict]:
    if not r.result:
        return []
    return [
        {
            "publisher": r.a.publisher,
            "dataset_a": r.a.id,
            "title_a": r.a.title,
            "dataset_b": r.b.id,
            "title_b": r.b.title,
            **asdict(m),
            "same_code": m.code_a == m.code_b,
            "tolerance_m": r.result.tolerance_m,
            "same_scale": r.same_scale,
        }
        for m in r.result.matches
    ]


class CsvOut:
    """Matches to ``path``, pairs to ``<path stem>_pairs.csv``."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.pairs_path = path.with_name(path.stem + "_pairs" + path.suffix)
        self._m = open(path, "w", newline="", encoding="utf-8")
        self._p = open(self.pairs_path, "w", newline="", encoding="utf-8")
        self.m = csv.DictWriter(
            self._m, fieldnames=MATCH_COLUMNS, extrasaction="ignore"
        )
        self.p = csv.DictWriter(self._p, fieldnames=PAIR_COLUMNS)
        self.m.writeheader()
        self.p.writeheader()

    def write(self, r: PairResult) -> None:
        self.p.writerow(pair_row(r))
        self.m.writerows(match_rows(r))

    def close(self) -> None:
        self._m.close()
        self._p.close()


# --------------------------------------------------------------------- run


def fetch_parquets(
    sheets: list[Sheet], jobs: int
) -> tuple[dict[str, Path], dict[str, str]]:
    """Local paths of the sheets' parquets, through the shared S3 cache."""
    import boto3
    from botocore.config import Config as BotoConfig
    import s3_cache

    bucket = os.getenv("BUCKET_NAME")
    if not bucket:
        raise SystemExit("BUCKET_NAME env var is required")
    profile = os.getenv("AWS_PROFILE") or None
    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    s3 = session.client("s3", config=BotoConfig(max_pool_connections=4 * max(1, jobs)))
    tmp = Path(os.getenv("TMPDIR", "/tmp")) / "seam_match"
    tmp.mkdir(parents=True, exist_ok=True)
    paths, errors = {}, {}

    def one(s: Sheet):
        return s, s3_cache.download_file(s3, bucket, s.s3_key, tmp / f"{s.id}.parquet")

    with ThreadPoolExecutor(max(1, jobs)) as pool:
        futures = [pool.submit(one, s) for s in sheets]
        for fut in as_completed(futures):
            try:
                s, path = fut.result()
                paths[s.id] = path
            except s3_cache.EgressCapExceeded:
                raise
            except Exception as e:  # noqa: BLE001 - one bad file shouldn't end the run
                errors[str(e)] = str(e)
    for s in sheets:
        if s.id not in paths:
            errors[s.id] = "download failed"
    return paths, errors


def select_pairs(
    sheets: list[Sheet],
    dataset_ids: list[str] | None,
    between: bool,
    computed: dict | None,
    redo: bool,
) -> list[tuple[Sheet, Sheet]]:
    pairs = touching_pairs(sheets)
    if dataset_ids:
        ids = set(dataset_ids)
        pairs = [
            (a, b)
            for a, b in pairs
            if (
                (a.id in ids and b.id in ids)
                if between
                else (a.id in ids or b.id in ids)
            )
        ]
    if not redo and computed is not None:
        pairs = [(a, b) for a, b in pairs if is_stale(a, b, computed.get((a.id, b.id)))]
    return pairs


def cmd_run(args) -> dict:
    from sqlalchemy import text  # noqa: F401 - fail early if missing

    engine = _engine()
    with engine.connect() as conn:
        have_tables = tables_exist(conn)
        if not args.dry_run and not have_tables:
            raise SystemExit(
                "seam_pair / seam_match don't exist: apply "
                "rocktalk/migrations/028_seam_match.sql, or use --dry-run --csv"
            )
        sheets = load_sheets(conn, args.publisher)
        computed = computed_pairs(conn) if have_tables else None
        pairs = select_pairs(sheets, args.dataset_id, args.between, computed, args.redo)
        if args.limit:
            pairs = pairs[: args.limit]
        needed = sorted(
            {s.id: s for p in pairs for s in p}.values(), key=lambda s: s.id
        )
        codes = load_feature_codes(conn, [s.id for s in needed])
    log.info("%d touching pairs to compute, over %d sheets", len(pairs), len(needed))
    if not pairs:
        return {"pairs": 0}

    t0 = time.monotonic()
    paths, fetch_errors = fetch_parquets(needed, args.jobs)
    log.info("%d parquets ready (%.0f s)", len(paths), time.monotonic() - t0)
    reader = Reader(paths, codes, args.duckdb_memory)
    out = CsvOut(args.csv) if args.csv else None
    stats: Counter = Counter()
    pending: list[PairResult] = []

    def flush():
        if pending and not args.dry_run:
            with engine.begin() as conn:
                write_pairs(conn, pending)
        pending.clear()

    try:
        with ThreadPoolExecutor(max(1, args.jobs)) as pool:
            futures = [
                pool.submit(process_pair, a, b, reader)
                for a, b in pairs
                if a.id in paths and b.id in paths
            ]
            stats["skipped_no_parquet"] = len(pairs) - len(futures)
            for i, fut in enumerate(as_completed(futures), 1):
                r = fut.result()
                if out:
                    out.write(r)
                if r.error:
                    stats["errors"] += 1
                    log.warning("%s / %s: %s", r.a.id, r.b.id, r.error)
                else:
                    stats["pairs"] += 1
                    stats["pairs_meeting"] += meets(
                        r.result.seam_length_a_m,
                        r.result.seam_length_b_m,
                        r.result.tolerance_m,
                    )
                    stats["matches"] += len(r.result.matches)
                    stats["same_code_matches"] += sum(
                        m.code_a == m.code_b for m in r.result.matches
                    )
                    pending.append(r)
                if len(pending) >= 50:
                    flush()
                if i % 100 == 0 or i == len(futures):
                    log.info(
                        "%d / %d pairs (%.0f s)", i, len(futures), time.monotonic() - t0
                    )
        flush()
    finally:
        if out:
            out.close()
    stats["seconds"] = round(time.monotonic() - t0)
    result = {**stats, "written": not args.dry_run}
    if fetch_errors:
        result["download_errors"] = list(fetch_errors.values())[:20]
    if out:
        result["csv"] = str(args.csv)
        result["pairs_csv"] = str(out.pairs_path)
    return result


# ---------------------------------------------------------------- evidence


@dataclass
class Evidence:
    """What the seam says about one occurrence pair (dataset, code) x
    (other dataset, other code)."""

    kind: str  # see classify()
    shared_length_m: float = 0.0
    share: float = 0.0  # of the first occurrence's seam edge, facing the other
    other_share: float = 0.0
    edge_m: float = 0.0  # the first occurrence's seam edge
    other_edge_m: float = 0.0


class SeamIndex:
    """Seam pairs and matches in memory, looked up in either direction."""

    def __init__(self):
        self.pairs: dict[tuple[str, str], dict] = {}  # both orders -> the stored row
        self.matches: list[dict] = []  # as stored: dataset_a < dataset_b
        # (dataset, other dataset) -> {(code, other code): row in that direction}
        self.faced: dict[tuple[str, str], dict[tuple[str, str], dict]] = defaultdict(
            dict
        )
        # (dataset, other dataset) -> {code: its seam edge}
        self.edges: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)

    def add_pair(self, a: str, b: str, row: dict) -> None:
        self.pairs[(a, b)] = self.pairs[(b, a)] = row

    def add_match(self, m: dict) -> None:
        a, b = m["dataset_a"], m["dataset_b"]
        ca, cb = m["code_a"], m["code_b"]
        fwd = {
            "shared_length_m": float(m["shared_length_m"]),
            "share": float(m["share_a"]),
            "other_share": float(m["share_b"]),
            "edge_m": float(m["edge_a_m"]),
            "other_edge_m": float(m["edge_b_m"]),
        }
        rev = {
            "shared_length_m": fwd["shared_length_m"],
            "share": fwd["other_share"],
            "other_share": fwd["share"],
            "edge_m": fwd["other_edge_m"],
            "other_edge_m": fwd["edge_m"],
        }
        self.matches.append(m)
        self.faced[(a, b)][(ca, cb)] = fwd
        self.faced[(b, a)][(cb, ca)] = rev
        self.edges[(a, b)][ca] = fwd["edge_m"]
        self.edges[(b, a)][cb] = fwd["other_edge_m"]

    @classmethod
    def from_db(cls, conn, publisher: str | None = None) -> "SeamIndex":
        from sqlalchemy import text

        idx = cls()
        where = "WHERE p.publisher ILIKE :publisher" if publisher else ""
        params = {"publisher": publisher} if publisher else {}
        for r in conn.execute(
            text(f"""
                SELECT p.dataset_a::text AS dataset_a, p.dataset_b::text AS dataset_b, p.publisher,
                       da.title AS title_a, db.title AS title_b, p.scale_a, p.scale_b,
                       p.tolerance_m, p.offset_m, p.edge_length_m, p.seam_length_a_m,
                       p.seam_length_b_m
                  FROM seam_pair p
                  JOIN dataset da ON da.id = p.dataset_a
                  JOIN dataset db ON db.id = p.dataset_b {where}"""),
            params,
        ).mappings():
            idx.add_pair(r["dataset_a"], r["dataset_b"], dict(r))
        for r in conn.execute(
            text(f"""
                SELECT m.dataset_a::text AS dataset_a, m.code_a, m.dataset_b::text AS dataset_b,
                       m.code_b, m.shared_length_m, m.share_a, m.share_b, m.edge_a_m, m.edge_b_m
                  FROM seam_match m JOIN seam_pair p USING (dataset_a, dataset_b) {where}"""),
            params,
        ).mappings():
            idx.add_match(dict(r))
        return idx

    @classmethod
    def from_csv(cls, matches: Path) -> "SeamIndex":
        idx = cls()
        pairs = matches.with_name(matches.stem + "_pairs" + matches.suffix)
        with open(pairs, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if not r["error"]:
                    idx.add_pair(r["dataset_a"], r["dataset_b"], r)
        with open(matches, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                idx.add_match(r)
        return idx

    def classify(self, d1: str, c1: str, d2: str, c2: str) -> Evidence:
        """What the seam between d1 and d2 says about c1 on d1 and c2 on d2:

        - ``not_computed``: no seam pair (the sheets overlap, aren't
          neighbours, or haven't been run);
        - ``no_seam``: computed, but the sheets' footprints don't meet, or
          meet only at a corner (``meets``);
        - ``off_seam``: neither unit reaches the seam (``REACH_TOLERANCES``);
        - ``one_side``: only one does;
        - ``continues``: both do, and face each other along at least
          ``CONTINUES_SHARE`` of either one's seam edge;
        - ``breaks``: both do along at least ``BREAKS_REACH_TOLERANCES``,
          and face each other along less than ``BREAKS_SHARE`` of both;
        - ``weak``: both do, in between.
        """
        pair = self.pairs.get((d1, d2))
        if pair is None:
            return Evidence("not_computed")
        tol = float(pair["tolerance_m"])
        if not meets(
            float(pair["seam_length_a_m"]), float(pair["seam_length_b_m"]), tol
        ):
            return Evidence("no_seam")
        e1 = self.edges[(d1, d2)].get(c1, 0.0)
        e2 = self.edges[(d2, d1)].get(c2, 0.0)
        f = self.faced[(d1, d2)].get((c1, c2))
        ev = Evidence("", edge_m=e1, other_edge_m=e2)
        if f:
            ev.shared_length_m, ev.share, ev.other_share = (
                f["shared_length_m"],
                f["share"],
                f["other_share"],
            )
        reach = REACH_TOLERANCES * tol
        reached = (e1 >= reach) + (e2 >= reach)
        if reached == 0:
            ev.kind = "off_seam"
        elif reached == 1:
            ev.kind = "one_side"
        elif (
            max(ev.share, ev.other_share) >= CONTINUES_SHARE
            and ev.shared_length_m >= reach
        ):
            ev.kind = "continues"
        elif (
            max(ev.share, ev.other_share) < BREAKS_SHARE
            and min(e1, e2) >= BREAKS_REACH_TOLERANCES * tol
        ):
            ev.kind = "breaks"
        else:
            ev.kind = "weak"
        return ev


EVIDENCE_KINDS = (
    "continues",
    "weak",
    "breaks",
    "one_side",
    "off_seam",
    "no_seam",
    "not_computed",
)


# ------------------------------------------------------------------ report


def load_index(args, conn) -> SeamIndex:
    """The seam tables, or a dry run's CSVs (``--matches-csv``)."""
    if getattr(args, "matches_csv", None):
        idx = SeamIndex.from_csv(args.matches_csv)
        if getattr(args, "publisher", None):
            import fnmatch

            pattern = args.publisher.replace("%", "*").replace("_", "?").lower()
            keep = {
                k
                for k, r in idx.pairs.items()
                if fnmatch.fnmatchcase((r.get("publisher") or "").lower(), pattern)
            }
            sub = SeamIndex()
            for a, b in keep:
                if a < b:
                    sub.add_pair(a, b, idx.pairs[(a, b)])
            for m in idx.matches:
                if (m["dataset_a"], m["dataset_b"]) in keep:
                    sub.add_match(m)
            idx = sub
        return idx
    if not tables_exist(conn):
        raise SystemExit(
            "seam_pair / seam_match don't exist yet (migration 028): "
            "pass --matches-csv from a dry run"
        )
    return SeamIndex.from_db(conn, getattr(args, "publisher", None))


def _f(v) -> float:
    return float(v) if v not in (None, "") else 0.0


def is_candidate(m: dict, tol: float, share: float = REVIEW_SHARE) -> bool:
    """A different-code row facing along most of both codes' edges."""
    return (
        m["code_a"] != m["code_b"]
        and min(_f(m["share_a"]), _f(m["share_b"])) >= share
        and _f(m["shared_length_m"]) >= REACH_TOLERANCES * tol
        and not ({m["code_a"].lower(), m["code_b"].lower()} & PLACEHOLDER_CODES)
    )


def continues_row(m: dict, tol: float) -> bool:
    return (
        m["code_a"] == m["code_b"]
        and max(_f(m["share_a"]), _f(m["share_b"])) >= CONTINUES_SHARE
        and _f(m["shared_length_m"]) >= REACH_TOLERANCES * tol
    )


def report(idx: SeamIndex) -> dict:
    """Seam pairs and matches by publisher."""
    rows: dict[str, Counter] = defaultdict(Counter)
    km: dict[str, float] = defaultdict(float)
    for (a, b), p in idx.pairs.items():
        if a > b:
            continue
        pub = p.get("publisher") or ""
        tol = _f(p["tolerance_m"])
        la, lb = _f(p["seam_length_a_m"]), _f(p["seam_length_b_m"])
        r = rows[pub]
        r["pairs"] += 1
        r["meeting"] += meets(la, lb, tol)
        r["offset_over_20m"] += meets(la, lb, tol) and _f(p.get("offset_m")) > 20
        km[pub] += (la + lb) / 2 / 1000
    for m in idx.matches:
        p = idx.pairs[(m["dataset_a"], m["dataset_b"])]
        tol, r = _f(p["tolerance_m"]), rows[p.get("publisher") or ""]
        r["same_code_rows"] += m["code_a"] == m["code_b"]
        r["same_code_continues"] += continues_row(m, tol)
        r["different_code_candidates"] += is_candidate(m, tol)
    keys = (
        "pairs",
        "meeting",
        "offset_over_20m",
        "same_code_rows",
        "same_code_continues",
        "different_code_candidates",
    )
    by_pub = [
        {"publisher": pub, **{k: r[k] for k in keys}, "seam_km": round(km[pub], 1)}
        for pub, r in sorted(rows.items(), key=lambda kv: -kv[1]["pairs"])
    ]
    return {
        "total": {k: sum(r.get(k, 0) for r in by_pub) for k in keys},
        "by_publisher": by_pub,
    }


def cmd_report(args) -> dict:
    with _engine().connect() as conn:
        return report(load_index(args, conn))


# ------------------------------------------------------------------ review

# Codes that stand for no unit: their seam rows are never mappings to review.
PLACEHOLDER_CODES = {"no data", "nodata", "unmapped", "not mapped", "none", "unknown"}
REVIEW_COLUMNS = (
    "publisher",
    "dataset_a",
    "title_a",
    "scale_a",
    "code_a",
    "name_a",
    "description_a",
    "dataset_b",
    "title_b",
    "scale_b",
    "code_b",
    "name_b",
    "description_b",
    "same_fold",
    "shared_length_m",
    "share_a",
    "share_b",
    "edge_a_m",
    "edge_b_m",
    "tolerance_m",
    "verdict",
    "note",
)


def unit_text(conn, occurrences: set[tuple[str, str]]) -> dict[tuple[str, str], dict]:
    """{(dataset_id, unit_code_norm): {name, description}} from map_unit_best."""
    from sqlalchemy import text

    ids = sorted({d for d, _ in occurrences})
    out = {}
    for i in range(0, len(ids), 200):
        for r in conn.execute(
            text("""
                SELECT dataset_id::text AS d, unit_code_norm AS c, name,
                       left(regexp_replace(description, '[[:space:]]+', ' ', 'g'), 300) AS description
                  FROM map_unit_best WHERE dataset_id = ANY(CAST(:ids AS uuid[]))"""),
            {"ids": ids[i : i + 200]},
        ).mappings():
            if (r["d"], r["c"]) in occurrences:
                out[(r["d"], r["c"])] = {
                    "name": r["name"],
                    "description": r["description"],
                }
    return out


def review_rows(idx: SeamIndex, share: float = REVIEW_SHARE) -> list[dict]:
    out = []
    for m in idx.matches:
        p = idx.pairs[(m["dataset_a"], m["dataset_b"])]
        tol = _f(p["tolerance_m"])
        if not is_candidate(m, tol, share):
            continue
        out.append(
            {
                **{
                    k: p.get(k)
                    for k in (
                        "publisher",
                        "title_a",
                        "title_b",
                        "scale_a",
                        "scale_b",
                        "tolerance_m",
                    )
                },
                **{
                    k: m[k]
                    for k in (
                        "dataset_a",
                        "code_a",
                        "dataset_b",
                        "code_b",
                        "shared_length_m",
                        "share_a",
                        "share_b",
                        "edge_a_m",
                        "edge_b_m",
                    )
                },
                "same_fold": fold_unit_code(m["code_a"]) == fold_unit_code(m["code_b"]),
                "verdict": "",
                "note": "",
            }
        )
    out.sort(key=lambda r: (r["publisher"] or "", -_f(r["shared_length_m"])))
    return out


def cmd_review(args) -> dict:
    """Different codes that face each other along most of both edges: a
    candidate cross-sheet code mapping each, to review."""
    with _engine().connect() as conn:
        rows = review_rows(load_index(args, conn), args.share)
        text_of = unit_text(
            conn,
            {(r["dataset_a"], r["code_a"]) for r in rows}
            | {(r["dataset_b"], r["code_b"]) for r in rows},
        )
    for r in rows:
        for side in ("a", "b"):
            t = text_of.get((r[f"dataset_{side}"], r[f"code_{side}"]), {})
            r[f"name_{side}"], r[f"description_{side}"] = (
                t.get("name"),
                t.get("description"),
            )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return {
        "candidates": len(rows),
        "out": str(args.out),
        "by_publisher": dict(Counter(r["publisher"] for r in rows).most_common()),
    }


# ---------------------------------------------------------------- evaluate

# Same-code occurrence pairs on touching sheets, with #219's text similarity
# (first 2,000 characters, lowercased, whitespace collapsed).
NEIGHBOR_SQL = """
WITH u AS MATERIALIZED (
    SELECT m.dataset_id, m.unit_code_norm, m.name, m.description_source,
           lower(regexp_replace(left(m.description, 2000), '\\s+', ' ', 'g')) AS t
      FROM map_unit_best m
     WHERE m.dataset_id = ANY(CAST(:ids AS uuid[])) AND btrim(coalesce(m.description, '')) <> ''
)
SELECT a.dataset_id::text AS dataset_a, b.dataset_id::text AS dataset_b, a.unit_code_norm AS code,
       a.name AS name_a, b.name AS name_b,
       CASE WHEN a.t = b.t THEN 1.0 ELSE similarity(a.t, b.t) END AS similarity
  FROM u a JOIN u b ON b.unit_code_norm = a.unit_code_norm AND a.dataset_id::text < b.dataset_id::text
 WHERE (a.dataset_id::text, b.dataset_id::text) IN (SELECT * FROM unnest(CAST(:pa AS text[]), CAST(:pb AS text[])))
"""

SIMILARITY_BANDS = (
    (1.0, "identical"),
    (0.8, ">=0.8"),
    (0.5, "0.5-0.8"),
    (0.3, "0.3-0.5"),
    (0.0, "<0.3"),
)


def similarity_band(s: float) -> str:
    for lo, name in SIMILARITY_BANDS:
        if s >= lo:
            return name
    return "<0.3"


def _norm_name(s: str | None) -> str:
    return " ".join((s or "").lower().split())


def read_labels(path: Path, scored: Path | None = None) -> list[dict]:
    """A labelled sample of occurrence pairs (#220's
    ``rocktalk/units/unit_group_labels.csv``): columns dataset_id_a,
    unit_code_norm_a, dataset_id_b, unit_code_norm_b (dataset_a/code_a/...
    also work) and ``label`` or ``verdict`` (same_text / same_unit /
    different_unit).

    What #220's rules decide without the seam comes from a ``predicted``
    column (identical / near_duplicate / same_unit, blank for none), or
    from ``scored``: ``group_units.py evaluate --scored-out``, joined on
    pair_id, where a pair the grouping keeps apart predicts nothing."""
    decided: dict[str, str] = {}
    if scored:
        with open(scored, newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                decided[r["pair_id"]] = (
                    "" if r.get("outcome") == "apart" else (r.get("link") or "grouped")
                )
    out = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            label = (r.get("label") or r.get("verdict") or "").strip()
            if not label:
                continue
            predicted = decided.get(r.get("pair_id") or "", r.get("predicted") or "")
            out.append(
                {
                    "d1": r.get("dataset_id_a") or r.get("dataset_a"),
                    "c1": r.get("unit_code_norm_a") or r.get("code_a"),
                    "d2": r.get("dataset_id_b") or r.get("dataset_b"),
                    "c2": r.get("unit_code_norm_b") or r.get("code_b"),
                    "label": label,
                    "predicted": predicted.strip() or None,
                    "publisher": r.get("publisher"),
                }
            )
    if scored and not any(r["predicted"] for r in out):
        raise SystemExit(f"no pair_id of {path} is in {scored}")
    return out


def _prf(pred: list[bool], truth: list[bool]) -> dict:
    tp = sum(p and t for p, t in zip(pred, truth))
    fp = sum(p and not t for p, t in zip(pred, truth))
    fn = sum(t and not p for p, t in zip(pred, truth))
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "recall": round(tp / (tp + fn), 3) if tp + fn else None,
    }


def evaluate_labels(idx: SeamIndex, labels: list[dict]) -> dict:
    """Seam evidence against hand labels: a crosstab, and, where the sample
    carries #220's own predictions, how the seam changes same_unit precision
    and recall (link on rules OR continues; rules AND NOT breaks)."""
    cross: dict[str, Counter] = defaultdict(Counter)
    rows = []
    for r in labels:
        ev = idx.classify(r["d1"], r["c1"], r["d2"], r["c2"])
        cross[r["label"]][ev.kind] += 1
        rows.append((r, ev))
    out = {
        "labelled": len(labels),
        "crosstab": {lab: dict(c) for lab, c in sorted(cross.items())},
        "different_unit_confirmed_by_breaks": cross["different_unit"]["breaks"],
        "continues_precision": _prf(
            [ev.kind == "continues" for _, ev in rows],
            [r["label"] in ("same_text", "same_unit") for r, _ in rows],
        ),
    }
    if any(r["predicted"] is not None for r, _ in rows):
        truth = [r["label"] in ("same_text", "same_unit") for r, _ in rows]
        rules = [r["predicted"] is not None for r, _ in rows]
        out["rules"] = _prf(rules, truth)
        out["rules_or_continues"] = _prf(
            [p or ev.kind == "continues" for p, (_, ev) in zip(rules, rows)], truth
        )
        out["rules_and_not_breaks"] = _prf(
            [p and ev.kind != "breaks" for p, (_, ev) in zip(rules, rows)], truth
        )
        su = [(r, ev) for r, ev in rows if r["predicted"] == "same_unit"]
        out["same_unit_links"] = {
            "rules": _prf(
                [True] * len(su),
                [r["label"] in ("same_text", "same_unit") for r, _ in su],
            ),
            "rules_and_not_breaks": _prf(
                [ev.kind != "breaks" for _, ev in su],
                [r["label"] in ("same_text", "same_unit") for r, _ in su],
            ),
        }
    return out


def evaluate_neighbors(conn, idx: SeamIndex) -> dict:
    """Without labels: every same-code occurrence pair on computed seam
    pairs, by #219's text-similarity band and whether the names agree,
    against the seam evidence. Identical text is near-certainly the same
    unit, so its 'continues' rate is the recall to expect; low-similarity
    pairs that continue are the same unit described separately (UGS Zi)."""
    from sqlalchemy import text

    pairs = sorted({tuple(sorted(k)) for k in idx.pairs})
    ids = sorted({d for p in pairs for d in p})
    if not pairs:
        return {}
    rows = (
        conn.execute(
            text(NEIGHBOR_SQL),
            {"ids": ids, "pa": [p[0] for p in pairs], "pb": [p[1] for p in pairs]},
        )
        .mappings()
        .all()
    )
    table: dict[str, Counter] = defaultdict(Counter)
    names: dict[str, Counter] = defaultdict(Counter)
    examples: dict[str, list] = defaultdict(list)
    for r in rows:
        ev = idx.classify(r["dataset_a"], r["code"], r["dataset_b"], r["code"])
        band_name = similarity_band(float(r["similarity"]))
        table[band_name][ev.kind] += 1
        same_name = bool(_norm_name(r["name_a"])) and _norm_name(
            r["name_a"]
        ) == _norm_name(r["name_b"])
        names["same_name" if same_name else "different_name"][ev.kind] += 1
        if (
            band_name == "<0.3"
            and ev.kind in ("continues", "breaks")
            and len(examples[ev.kind]) < 15
        ):
            examples[ev.kind].append(
                {
                    "dataset_a": r["dataset_a"],
                    "dataset_b": r["dataset_b"],
                    "code": r["code"],
                    "name_a": r["name_a"],
                    "name_b": r["name_b"],
                    "similarity": round(float(r["similarity"]), 3),
                    "share": ev.share,
                    "other_share": ev.other_share,
                    "shared_length_m": ev.shared_length_m,
                }
            )
    order = [b for _, b in SIMILARITY_BANDS]
    return {
        "same_code_pairs": len(rows),
        "by_similarity": {b: dict(table[b]) for b in order if b in table},
        "by_name": {k: dict(v) for k, v in names.items()},
        "low_similarity_examples": dict(examples),
    }


def cmd_evaluate(args) -> dict:
    engine = _engine()
    with engine.connect() as conn:
        idx = load_index(args, conn)
        out: dict = {"seam_pairs": len(idx.pairs) // 2}
        if args.labels:
            out["labels"] = evaluate_labels(idx, read_labels(args.labels, args.scored))
        else:
            out["neighbors"] = evaluate_neighbors(conn, idx)
    return out


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="compute seam matches for touching sheet pairs")
    p.add_argument("--publisher", help="only this publisher's sheets (ILIKE)")
    p.add_argument(
        "--dataset-id", action="append", help="only pairs with this sheet (repeatable)"
    )
    p.add_argument(
        "--between",
        action="store_true",
        help="with --dataset-id: only pairs whose sheets are both listed",
    )
    p.add_argument(
        "--redo",
        action="store_true",
        help="recompute pairs already computed and current",
    )
    p.add_argument("--limit", type=int)
    p.add_argument("--dry-run", action="store_true", help="don't write to the database")
    p.add_argument(
        "--csv",
        type=Path,
        help="also write matches here, and pairs to <stem>_pairs.csv",
    )
    p.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    p.add_argument(
        "--duckdb-memory", default="1GB", help="DuckDB memory limit per thread"
    )
    p.set_defaults(func=cmd_run)

    def source_flags(p):
        p.add_argument(
            "--matches-csv",
            type=Path,
            help="read a dry run's --csv instead of the seam tables",
        )
        p.add_argument("--publisher", help="only this publisher's pairs (ILIKE)")

    p = sub.add_parser("report", help="seam pairs and matches by publisher")
    source_flags(p)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser(
        "review", help="different-code seam matches to review, by publisher"
    )
    source_flags(p)
    p.add_argument(
        "--share",
        type=float,
        default=REVIEW_SHARE,
        help="minimum share of both codes' seam edges",
    )
    p.add_argument("--out", type=Path, default=REVIEW_DIR / "seam_review.csv")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser(
        "evaluate", help="seam evidence against labels or text similarity"
    )
    p.add_argument(
        "--labels", type=Path, help="a labelled sample of occurrence pairs (#220)"
    )
    p.add_argument(
        "--scored",
        type=Path,
        help="with --labels: group_units.py evaluate --scored-out, for what the "
        "rules decide without the seam",
    )
    source_flags(p)
    p.set_defaults(func=cmd_evaluate)

    args = ap.parse_args(argv)
    print(json.dumps(args.func(args), indent=2, default=str))
    return 0


if __name__ == "__main__":
    import s3_cache

    with s3_cache.exit_on_cap():
        sys.exit(main())
