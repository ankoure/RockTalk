"""Build the map's vector tiles from every ingested dataset (#101).

The map draws geology from one PMTiles archive instead of GeoJSON from the
API. This script reads each ingested dataset's feature parquet (S3) and its
map units (Postgres), writes the polygons as GeoJSONSeq with a few
properties, and has tippecanoe build ``features.pmtiles``. Each data release
has its own archive, ``tiles/<release>/features.pmtiles``, which
``publish_release.py`` builds with this script; ``--upload`` alone puts it at
``s3://$BUCKET_NAME/tiles/features.pmtiles``, for while no release is current.
CloudFront serves the bucket's ``tiles/*`` at the same paths (terraform/cdn.tf),
so after uploading it invalidates CloudFront's cached copy in the distribution
``TILES_DISTRIBUTION_ID`` names. The batch runner's settings have it, and
rocktalk/pull_env.py copies it to a workstation.

Layers:

- ``geology``: every polygon, with
    - ``dataset_id``;
    - ``unit_code``: the feature's code from the dataset's unit column, as
      ``feature_unit_codes`` stores it. ``/units`` gives each unit's
      ``feature_codes``, so the map highlights a unit with a filter on these
      two, and ``/report`` lists the same codes;
    - ``classification`` (surficial, bedrock, mixed, other);
    - ``geomaterial_key``: the GeMS GeoMaterial hierarchy key of the unit
      the code belongs to (``01.01.01.04`` is glacial till), from
      ``harmonize_units.py`` (#12);
    - ``age_min_ma`` / ``age_max_ma``: its harmonised age interval;
    - ``unit_group``: the unit group of that unit (#222), when one publisher
      mapped it on several neighbouring maps: the group's id in the
      release, so a filter on it draws the unit on every map at once.
      ``/units`` and ``/features/at`` give it as ``group.id``. A grouped
      unit's lithology and age are its text's canonical values
      (``map_unit_canonical``, #221), so copies of one text colour alike.

    - ``minzoom``: the first zoom its map is drawn at, set by the map's
      scale (``minzoom_for_scale``): 1:24,000 quads from z10, 1:100,000
      sheets from z8, 1:1,000,000 state maps from z5.

  Properties with no value are left out.
- ``datasets``: each dataset's outline (the cells of a 128x128 grid over
  its extent that its polygons' bounding boxes touch), with ``dataset_id``,
  ``title``, ``map_scale``, ``classification`` and ``minzoom``. An outline is
  only in the tiles below its dataset's ``minzoom``, so low zooms show where
  the detailed maps are without drawing their polygons.

Zoom ranges are a tippecanoe feature filter on ``minzoom`` (``zoom_filter``),
not per-feature ``tippecanoe`` members: tippecanoe 2.49 keeps one polygon per
tile when the features carry such a member, even ``{"minzoom": 0}``.

The tiles carry no source attributes; clicking the map asks the API
(``/features/at``). Publish a release after an ingest batch, and after
``harmonize_units.py`` (the colours come from it). The corpus only grows, so
every build is a full one.

tippecanoe is a system binary, not a Python dependency:
``apt install tippecanoe`` (Ubuntu 24.04+) or build github.com/felt/tippecanoe.

Run:
    uv run python rocktalk/build_tiles.py                          # everything
    uv run python rocktalk/build_tiles.py --upload                 # ... to tiles/features.pmtiles
    uv run python rocktalk/build_tiles.py --bbox=-73.6,41.2,-69.9,42.9 --out ma.pmtiles
    uv run python rocktalk/build_tiles.py --publisher '%Utah%'
    uv run python rocktalk/build_tiles.py --schema release_20261122_153000 --out r.pmtiles

``--schema`` reads a data release's tables instead of the pipeline's (#192),
and so its copies of the parquets. ``publish_release.py`` builds each
release's tiles that way; the served tiles come from there, not from
``--upload``.

Parquets come through the shared S3 cache (s3_cache.py): each is downloaded
once for every worktree and revalidated by ETag, so a rebuild only fetches
what changed since, and ingest_features.py puts each parquet it writes into
the cache too. Serve a local build to the map with
``TILES_PATH=<file> uv run uvicorn rocktalk.api.main:app``.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import boto3
import duckdb
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
import pyarrow as pa
import shapely
from shapely.geometry import mapping
from dotenv import load_dotenv
from sqlalchemy import bindparam, create_engine, event, text

import s3_cache
import unit_codes
from api.catalog import scale_denominator
from api.features import STRIP_CHARS, json_path
from api.releases import SEARCH_PATH_SQL
from api.search import FeatureCode, code_units
from api.tiles import CACHE_CONTROL
from api.unit_groups import group_tables


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("build_tiles")

TILES_KEY = "tiles/features.pmtiles"
# z12 tiles hold coordinates to about 2 m, finer than any 1:12,000 map;
# MapLibre overzooms them past z12. A z13 level would double the archive.
MAX_ZOOM = 12
# Scale denominator of one CSS pixel per 0.28 mm at zoom 0, at 40°N, for
# MapLibre's 512-pixel tiles: 40,075 km * cos 40° / 512 / 0.00028 m.
ZOOM0_SCALE = 2.14e8
# A map shows this many zooms before its own scale (where one map millimetre
# is about 3.6 screen pixels): 1:24,000 at z10, not its native z13.
ZOOMS_BEFORE_NATIVE = 3
DEFAULT_SCALE = 100_000   # maps that state none: most are 1:24k-1:100k compilations
OUTLINE_GRID = 128        # cells across a dataset's extent, for its outline
GEOLOGY_LAYER = "geology"
DATASETS_LAYER = "datasets"

# Polygons only: some datasets also hold contacts or points.
POLYGON_TYPES = ("POLYGON", "MULTIPOLYGON")


# --------------------------------------------------------------- scales, zooms

def minzoom_for_scale(denominator: int | None, max_zoom: int = MAX_ZOOM) -> int:
    """The first zoom a map at this scale is drawn at: ZOOMS_BEFORE_NATIVE
    before the zoom whose pixel is 0.28 mm of the map."""
    s = denominator or DEFAULT_SCALE
    native = math.log2(ZOOM0_SCALE / s)
    return max(0, min(max_zoom, round(native) - ZOOMS_BEFORE_NATIVE))


# ----------------------------------------------------------------- the inputs

@dataclass
class Dataset:
    id: str
    s3_key: str
    unit_column: str | None
    title: str | None
    map_scale: str | None
    classification: str
    bbox: tuple[float, float, float, float]
    feature_count: int | None
    minzoom: int = 0


@dataclass
class UnitStyle:
    geomaterial_key: str | None
    age_min_ma: float | None
    age_max_ma: float | None
    group: int | None = None


CATALOG_SQL = """
SELECT id::text AS id, s3_feature_key, nullif(unit_column, '') AS unit_column, title,
       map_scale, classification, bbox_minx, bbox_miny, bbox_maxx, bbox_maxy, feature_count
  FROM dataset
 WHERE status = 'ingested' AND s3_feature_key IS NOT NULL {where}
 ORDER BY id
"""

# Every row of each unit, best first (map_unit_best's order, migration 018):
# the best row's harmonised values, else the next row's.
UNITS_SQL = """
SELECT dataset_id::text AS dataset_id, unit_code_norm, geomaterial_std_hkey,
       age_min_ma, age_max_ma
  FROM map_unit
 WHERE unit_code_norm IS NOT NULL AND dataset_id IN :ids
 ORDER BY dataset_id, unit_code_norm, coalesce(octet_length(description), 0) = 0,
          map_unit_source_rank(description_source)
"""


# The unit group of each unit of some datasets (#220), for groups with two
# or more members in ingested datasets: in a release, every group there;
# in the pipeline, a group whose other members aren't ingested is no group.
GROUPS_SQL = """
SELECT m.dataset_id::text AS dataset_id, m.unit_code_norm, m.group_id
  FROM unit_group_member m
 WHERE m.dataset_id IN :ids
   AND (SELECT count(*) FROM unit_group_member o
          JOIN dataset d ON d.id = o.dataset_id AND d.status = 'ingested'
         WHERE o.group_id = m.group_id) >= 2
"""
# A grouped unit's harmonised values, resolved for its text (#221).
CANONICAL_SQL = """
SELECT dataset_id::text AS dataset_id, unit_code_norm, geomaterial_std_hkey,
       age_min_ma, age_max_ma
  FROM map_unit_canonical
 WHERE dataset_id IN :ids
"""


def use_schema(engine, schema: str) -> None:
    """Every connection of ``engine`` reads ``schema``'s tables first: a data
    release's (#192). Raises on the first connection if it doesn't exist."""
    @event.listens_for(engine, "connect")
    def _search_path(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        try:
            # Plain DB-API: the driver's own paramstyle, not SQLAlchemy's.
            cur.execute(SEARCH_PATH_SQL.replace(":schema", "%(schema)s")
                        .replace(":is_local", "%(is_local)s"),
                        {"schema": schema, "is_local": False})
            if cur.fetchone() is None:
                raise SystemExit(f"--schema {schema}: no such schema")
        finally:
            cur.close()
        dbapi_conn.commit()


def load_catalog(engine, args) -> list[Dataset]:
    where, params = [], {}
    if args.dataset_id:
        where.append("id::text IN :dataset_ids")
        params["dataset_ids"] = args.dataset_id
    if args.publisher:
        where.append("publisher ILIKE :publisher")
        params["publisher"] = args.publisher
    if args.bbox:
        x0, y0, x1, y1 = args.bbox
        where.append("bbox_minx <= :x1 AND bbox_maxx >= :x0 AND bbox_miny <= :y1 AND bbox_maxy >= :y0")
        params.update(x0=x0, y0=y0, x1=x1, y1=y1)
    q = text(CATALOG_SQL.format(where="".join(f" AND {w}" for w in where)))
    if args.dataset_id:
        q = q.bindparams(bindparam("dataset_ids", expanding=True))
    with engine.connect() as conn:
        rows = conn.execute(q, params).mappings().all()
    out = []
    for r in rows:
        d = Dataset(r["id"], r["s3_feature_key"], r["unit_column"], r["title"], r["map_scale"],
                    r["classification"], (r["bbox_minx"], r["bbox_miny"], r["bbox_maxx"], r["bbox_maxy"]),
                    r["feature_count"])
        d.minzoom = minzoom_for_scale(scale_denominator(d.map_scale, d.title), args.max_zoom)
        out.append(d)
    return out


def load_unit_styles(engine, dataset_ids: list[str]) -> dict[str, dict[str, UnitStyle]]:
    """{dataset_id: {unit_code_norm: UnitStyle}}, each value from the best
    row of the unit that has one."""
    out: dict[str, dict[str, UnitStyle]] = defaultdict(dict)
    if not dataset_ids:
        return out
    q = text(UNITS_SQL).bindparams(bindparam("ids", expanding=True))
    with engine.connect() as conn:
        tables = group_tables(conn)
        for i in range(0, len(dataset_ids), 500):
            chunk = {"ids": dataset_ids[i:i + 500]}
            for r in conn.execute(q, chunk).mappings():
                st = out[r["dataset_id"]].setdefault(r["unit_code_norm"], UnitStyle(None, None, None))
                if st.geomaterial_key is None:
                    st.geomaterial_key = r["geomaterial_std_hkey"]
                if st.age_min_ma is None and st.age_max_ma is None:
                    st.age_min_ma, st.age_max_ma = r["age_min_ma"], r["age_max_ma"]
            if tables.groups:
                gq = text(GROUPS_SQL).bindparams(bindparam("ids", expanding=True))
                for r in conn.execute(gq, chunk).mappings():
                    st = out[r["dataset_id"]].get(r["unit_code_norm"])
                    if st is not None:
                        st.group = r["group_id"]
            if tables.canonical:
                cq = text(CANONICAL_SQL).bindparams(bindparam("ids", expanding=True))
                for r in conn.execute(cq, chunk).mappings():
                    st = out[r["dataset_id"]].get(r["unit_code_norm"])
                    if st is not None and st.group is not None:
                        apply_canonical(st, r)
    return out


def apply_canonical(st: UnitStyle, r) -> None:
    """A grouped unit's style from its text's resolved values (#221), where
    those have one; its own otherwise."""
    if r["geomaterial_std_hkey"] is not None:
        st.geomaterial_key = r["geomaterial_std_hkey"]
    if r["age_min_ma"] is not None or r["age_max_ma"] is not None:
        st.age_min_ma, st.age_max_ma = r["age_min_ma"], r["age_max_ma"]


def code_styles(raw_codes: list[str], styles: dict[str, UnitStyle]) -> dict[str, UnitStyle]:
    """Raw feature code -> the style of the unit it belongs to, by the
    rules /units uses to find a unit's polygons (``api.search.code_units``):
    the same normalised code, else another letter case, else the first part
    of a composite label that is a unit."""
    fcs = []
    for raw in raw_codes:
        u = unit_codes.parse_unit_code(raw)
        if u is not None:
            fcs.append(FeatureCode(raw=raw, norm=u.norm, components=tuple(u.components)))
    return {raw: styles[units[0]] for raw, units in code_units(styles, fcs).items()}


# ---------------------------------------------------------- one dataset's rows

def _lit(v) -> str:
    """A SQL literal. COPY statements take no parameters."""
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def unit_keys(con, path: str, unit_column: str | None) -> list[str]:
    """The attrs keys that hold the unit column. The ingester matches the
    column name without regard to case, and one-shapefile-per-unit datasets
    can spell it differently per layer, so every case variant is read,
    the exact name first."""
    if not unit_column:
        return []
    keys = [k for (k,) in con.execute(
        "SELECT DISTINCT unnest(json_keys(attrs)) FROM read_parquet(?)", [path]).fetchall()]
    want = unit_column.lower()
    return sorted((k for k in keys if k.lower() == want), key=lambda k: k != unit_column)


def code_sql(keys: list[str]) -> str:
    """The feature's unit code, as api.features.unit_code_sql gives it,
    from the first of ``keys`` that has a value."""
    if not keys:
        return "CAST(NULL AS VARCHAR)"
    vals = [f"json_extract_string(attrs, {_lit(json_path(k))})" for k in keys]
    v = vals[0] if len(vals) == 1 else f"coalesce({', '.join(vals)})"
    return (rf"nullif(regexp_replace(trim({v}, {_lit(STRIP_CHARS)}), "
            rf"'^(-?[0-9]+)\.0$', '\1'), '')")


@dataclass
class Built:
    dataset: Dataset
    features: int = 0
    codes: int = 0
    styled_codes: int = 0
    outline: dict | None = None
    error: str | None = None
    seconds: float = 0.0


def build_dataset(d: Dataset, path: Path, styles: dict[str, UnitStyle], out: Path,
                  memory_limit: str) -> Built:
    """Write ``d``'s polygons to ``out`` as GeoJSONSeq, and compute its outline.
    A dataset that runs out of memory (a few hold polygons of 100,000+
    vertices) is tried once more, single-threaded with four times the limit."""
    res = _build_dataset(d, path, styles, out, memory_limit, threads=2)
    if res.error and "OutOfMemory" in res.error:
        n, unit = re.fullmatch(r"(\d+)\s*([A-Za-z]+)", memory_limit).groups()
        res = _build_dataset(d, path, styles, out, f"{int(n) * 4}{unit}", threads=1)
    return res


def _build_dataset(d: Dataset, path: Path, styles: dict[str, UnitStyle], out: Path,
                   memory_limit: str, threads: int) -> Built:
    t0 = time.monotonic()
    res = Built(d)
    con = duckdb.connect(config={"memory_limit": memory_limit, "threads": threads,
                                 "preserve_insertion_order": False})
    try:
        con.execute("LOAD spatial")
        src = _lit(str(path))
        code = code_sql(unit_keys(con, str(path), d.unit_column))

        raw = [c for (c,) in con.execute(
            f"SELECT DISTINCT {code} AS c FROM read_parquet({src}) WHERE c IS NOT NULL").fetchall()]
        by_code = code_styles(raw, styles)
        res.codes, res.styled_codes = len(raw), len(by_code)
        con.register("code_style", pa.table({
            "code": pa.array(list(by_code), pa.string()),
            "gm": pa.array([s.geomaterial_key for s in by_code.values()], pa.string()),
            "amin": pa.array([s.age_min_ma for s in by_code.values()], pa.float64()),
            "amax": pa.array([s.age_max_ma for s in by_code.values()], pa.float64()),
            "grp": pa.array([s.group for s in by_code.values()], pa.int32()),
        }))
        types = ", ".join(map(_lit, POLYGON_TYPES))
        res.features = con.execute(f"""
COPY (
    SELECT 'Feature' AS type,
           {{'dataset_id': {_lit(d.id)}, 'unit_code': f.code,
             'classification': {_lit(d.classification)}, 'geomaterial_key': s.gm,
             'age_min_ma': s.amin, 'age_max_ma': s.amax, 'unit_group': s.grp,
             'minzoom': {d.minzoom}}} AS properties,
           ST_AsGeoJSON(ST_Force2D(f.geom)) AS geometry  -- tippecanoe drops Z, with a warning
      FROM (SELECT {code} AS code, geom FROM read_parquet({src})
             WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)
               AND ST_GeometryType(geom)::VARCHAR IN ({types})) f
      LEFT JOIN code_style s ON s.code = f.code
) TO {_lit(str(out))} (FORMAT json)""").fetchone()[0]
        if d.minzoom > 0 and res.features:
            res.outline = outline(con, src, d)
    except Exception as e:
        res.error = f"{type(e).__name__}: {e}"
        out.unlink(missing_ok=True)
    finally:
        con.close()
    res.seconds = time.monotonic() - t0
    return res


def outline(con, src: str, d: Dataset) -> dict | None:
    """The dataset's outline as a GeoJSON Feature: the union of its
    polygons' bounding boxes, snapped outwards to a OUTLINE_GRID-cell grid
    over its extent, so a statewide map's outline follows the state rather
    than its rectangle, without unioning 100,000 polygons."""
    x0, y0, x1, y1 = d.bbox
    cell = max(x1 - x0, y1 - y0, 1e-6) / OUTLINE_GRID
    rows = con.execute(f"""
SELECT DISTINCT floor((ST_XMin(geom) - {x0!r}) / {cell!r})::BIGINT,
                floor((ST_YMin(geom) - {y0!r}) / {cell!r})::BIGINT,
                floor((ST_XMax(geom) - {x0!r}) / {cell!r})::BIGINT,
                floor((ST_YMax(geom) - {y0!r}) / {cell!r})::BIGINT
  FROM read_parquet({src})
 WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)""").fetchall()
    if not rows:
        return None
    boxes = shapely.box(*[[x0 + r[0] * cell for r in rows], [y0 + r[1] * cell for r in rows],
                          [x0 + (r[2] + 1) * cell for r in rows], [y0 + (r[3] + 1) * cell for r in rows]])
    shape = shapely.union_all(boxes).simplify(cell / 2)
    if shape.is_empty:
        return None
    return {
        "type": "Feature",
        "properties": {k: v for k, v in {
            "dataset_id": d.id, "title": (d.title or "")[:200] or None,
            "map_scale": d.map_scale, "classification": d.classification,
            "minzoom": d.minzoom, "feature_count": d.feature_count,
        }.items() if v is not None},
        "geometry": mapping(shape),
    }


# --------------------------------------------------------------- the parquets

# ----------------------------------------------------------------- tippecanoe

def zoom_filter(max_zoom: int) -> dict:
    """tippecanoe's -j feature filter: geology from its ``minzoom`` up,
    outlines below it. Legacy filters only compare ``$zoom`` with a constant,
    so there is a clause per zoom."""
    zooms = range(max_zoom + 1)
    return {
        GEOLOGY_LAYER: ["any", *(["all", ["==", "minzoom", z], [">=", "$zoom", z]] for z in zooms)],
        DATASETS_LAYER: ["any", *(["all", ["==", "minzoom", z], ["<", "$zoom", z]] for z in zooms)],
    }


def tippecanoe_command(geology: Path, datasets: Path, out: Path, tmpdir: Path,
                       max_zoom: int, description: str) -> list[str]:
    return [
        "tippecanoe", "-o", str(out), "--force",
        "--read-parallel",
        "--minimum-zoom=0", f"--maximum-zoom={max_zoom}",
        "-L", json.dumps({"file": str(geology), "layer": GEOLOGY_LAYER}),
        "-L", json.dumps({"file": str(datasets), "layer": DATASETS_LAYER}),
        "-j", json.dumps(zoom_filter(max_zoom)),
        # Adjacent polygons are simplified along the same line, so a map
        # stays a seamless cover at low zooms instead of growing slivers.
        "--detect-shared-borders",
        # Where a tile is still too big, merge its smallest polygons into
        # their neighbours rather than leave holes.
        "--coalesce-smallest-as-needed",
        "--simplification=2",
        "--temporary-directory", str(tmpdir),
        "--name", "RockTalk geology",
        "--attribution", "USGS NGMDB and state geological surveys",
        "--description", description,
        "--quiet",
    ]


# ------------------------------------------------------------------- the CDN

def invalidate_cdn(cloudfront, distribution_id: str, key: str) -> str:
    """Have CloudFront drop its cached copy of ``key`` (one path, so it counts
    once against the 1,000 free invalidation paths a month). The next request
    for it reads the new archive from the bucket. Returns the invalidation's id;
    it completes within a few minutes."""
    r = cloudfront.create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={
            "Paths": {"Quantity": 1, "Items": [f"/{key}"]},
            "CallerReference": f"build_tiles-{time.time_ns()}",
        })
    return r["Invalidation"]["Id"]


# ----------------------------------------------------------------------- main

def _bbox(s: str) -> tuple[float, float, float, float]:
    try:
        vals = tuple(float(v) for v in s.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("minx,miny,maxx,maxy") from None
    if len(vals) != 4:
        raise argparse.ArgumentTypeError("minx,miny,maxx,maxy")
    return vals


def refresh_cdn(session, key: str) -> bool:
    """Invalidate CloudFront's copy of the uploaded archive. False if that
    failed: the map keeps the old tiles until the edge's copy expires."""
    distribution = os.getenv("TILES_DISTRIBUTION_ID")
    if not distribution:
        log.warning("TILES_DISTRIBUTION_ID isn't set, so CloudFront keeps serving the old "
                    "tiles for up to a day (`uv run python rocktalk/pull_env.py pull` gets it)")
        return True
    try:
        inv = invalidate_cdn(session.client("cloudfront"), distribution, key)
    except (BotoCoreError, ClientError) as e:
        log.error("couldn't invalidate CloudFront's copy (%s). Run: aws cloudfront "
                  "create-invalidation --distribution-id %s --paths /%s", e, distribution, key)
        return False
    log.info("invalidated /%s in CloudFront (%s): the map gets the new tiles within minutes",
             key, inv)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=Path("features.pmtiles"),
                    help="the archive to write (default ./features.pmtiles)")
    ap.add_argument("--upload", action="store_true",
                    help=f"upload it to s3://$BUCKET_NAME/{TILES_KEY} (served while no data "
                         "release is current), or to --tiles-key, and invalidate CloudFront's "
                         "copy ($TILES_DISTRIBUTION_ID)")
    ap.add_argument("--tiles-key", default=TILES_KEY, help="the S3 key --upload writes")
    ap.add_argument("--allow-failures", action="store_true",
                    help="upload even if some datasets couldn't be read (they're left out)")
    ap.add_argument("--cache-dir", type=Path,
                    help="deprecated: parquets are cached in the shared S3 cache (s3_cache.py); "
                         "this folder only gets links to them")
    ap.add_argument("--workdir", type=Path, help="GeoJSONSeq and tippecanoe temp files "
                    "(default: a temp dir, removed afterwards)")
    ap.add_argument("--keep", action="store_true", help="keep --workdir's files")
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1),
                    help="datasets read at once (default 8)")
    ap.add_argument("--max-zoom", type=int, default=MAX_ZOOM)
    ap.add_argument("--dataset-id", action="append", help="only these datasets")
    ap.add_argument("--publisher", help="only datasets whose publisher matches (ILIKE)")
    ap.add_argument("--bbox", type=_bbox, help="only datasets overlapping minx,miny,maxx,maxy")
    ap.add_argument("--duckdb-memory", default="2GB", help="memory limit per dataset read")
    ap.add_argument("--schema", help="read this data release's tables (release_<id>) instead "
                                     "of the pipeline's; publish_release.py passes it")
    args = ap.parse_args(argv)

    connection = os.getenv("CONNECTION_STRING")
    bucket = os.getenv("BUCKET_NAME")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")
    if not shutil.which("tippecanoe"):
        raise SystemExit("tippecanoe isn't on PATH: apt install tippecanoe, "
                         "or build it from github.com/felt/tippecanoe")
    profile = os.getenv("AWS_PROFILE") or None
    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    s3 = session.client("s3", config=BotoConfig(max_pool_connections=4 * max(1, args.jobs)))
    engine = create_engine(connection)
    if args.schema:
        use_schema(engine, args.schema)
    duckdb.connect().execute("INSTALL spatial")

    t_start = time.monotonic()
    datasets = load_catalog(engine, args)
    if not datasets:
        raise SystemExit("no ingested datasets match")
    styles = load_unit_styles(engine, [d.id for d in datasets])
    log.info("%d datasets, %d with harmonised units", len(datasets), len(styles))

    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="build_tiles-"))
    cache = args.cache_dir or workdir / "parquet"
    for p in (workdir / "geology", workdir / "tmp", cache):
        p.mkdir(parents=True, exist_ok=True)

    def one(d: Dataset) -> Built:
        try:
            path = s3_cache.download_file(s3, bucket, d.s3_key, cache / f"{d.id}.parquet")
        except Exception as e:  # not EgressCapExceeded, which ends the build
            return Built(d, error=f"download: {e}")
        return build_dataset(d, path, styles.get(d.id, {}), workdir / "geology" / f"{d.id}.geojsonl",
                             args.duckdb_memory)

    results: list[Built] = []
    with ThreadPoolExecutor(max(1, args.jobs)) as pool:
        futures = [pool.submit(one, d) for d in datasets]
        for i, fut in enumerate(as_completed(futures), 1):
            r = fut.result()
            results.append(r)
            if r.error:
                log.warning("%s (%s): %s", r.dataset.id, r.dataset.title, r.error)
            if i % 100 == 0 or i == len(futures):
                log.info("read %d/%d datasets", i, len(futures))
    t_read = time.monotonic()

    ok = sorted((r for r in results if not r.error and r.features), key=lambda r: r.dataset.id)
    geology = workdir / "geology.geojsonl"
    with open(geology, "wb") as dst:
        for r in ok:
            with open(workdir / "geology" / f"{r.dataset.id}.geojsonl", "rb") as src:
                shutil.copyfileobj(src, dst, 16 * 1024 * 1024)
    shutil.rmtree(workdir / "geology")
    outlines = workdir / "datasets.geojsonl"
    with open(outlines, "w") as f:
        for r in ok:
            if r.outline:
                f.write(json.dumps(r.outline) + "\n")

    n_features = sum(r.features for r in ok)
    built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    description = json.dumps({"built_at": built_at, "datasets": len(ok), "features": n_features}
                             | ({"schema": args.schema} if args.schema else {}))
    log.info("tippecanoe: %d features from %d datasets (%.1f GB of GeoJSONSeq)",
             n_features, len(ok), geology.stat().st_size / 1e9)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    cmd = tippecanoe_command(geology, outlines, args.out, workdir / "tmp", args.max_zoom, description)
    subprocess.run(cmd, check=True)
    t_tiles = time.monotonic()

    size = args.out.stat().st_size
    failed = [r for r in results if r.error]
    styled = sum(r.styled_codes for r in ok)
    codes = sum(r.codes for r in ok)
    log.info("wrote %s: %.1f MB, %d datasets, %d features; %d unit codes, %d with a "
             "harmonised unit; %d datasets failed", args.out, size / 1e6, len(ok), n_features,
             codes, styled, len(failed))
    log.info("timing: read %.0f s, tippecanoe %.0f s, total %.0f s",
             t_read - t_start, t_tiles - t_read, t_tiles - t_start)
    for r in sorted(ok, key=lambda r: -r.seconds)[:5]:
        log.info("slowest read: %.0f s, %d features: %s", r.seconds, r.features, r.dataset.title)
    for r in failed:
        log.error("left out %s (%s): %s", r.dataset.id, r.dataset.title, r.error)

    cdn_failed = False
    if args.upload and failed and not args.allow_failures:
        log.error("not uploading: %d datasets failed (--allow-failures to upload anyway)", len(failed))
    elif args.upload:
        s3.upload_file(str(args.out), bucket, args.tiles_key,
                       ExtraArgs={"ContentType": "application/vnd.pmtiles",
                                  "CacheControl": CACHE_CONTROL})
        log.info("uploaded s3://%s/%s (%.0f s)", bucket, args.tiles_key, time.monotonic() - t_tiles)
        cdn_failed = not refresh_cdn(session, args.tiles_key)

    if not args.keep:
        geology.unlink(missing_ok=True)
        outlines.unlink(missing_ok=True)
        shutil.rmtree(workdir / "tmp", ignore_errors=True)
        if not args.workdir:  # a temp dir, with the parquets unless --cache-dir
            shutil.rmtree(workdir, ignore_errors=True)
    return 1 if failed or cdn_failed else 0


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        raise SystemExit(main())
