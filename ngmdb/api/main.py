"""Bbox report API.

GET /report?minx=&miny=&maxx=&maxy=&classification=
    -> { bbox, datasets: [ { id, title, ..., features: [ { unit_label, attrs, geometry } ] } ] }

Flow:
  1. Postgres filter on Dataset.bbox_* → candidate dataset rows + s3 keys
  2. DuckDB over the union of candidate parquets, ST_Intersects with the bbox
  3. Regroup features by dataset_id, merge with Postgres metadata, return JSON

GET /units?q=&bbox=|minx..maxy&geomaterial=&source=&min_confidence=&fuzzy=&limit=
    -> full-text search over map unit descriptions (issue #11)
GET /units/{id}/features?bbox=|minx..maxy
    -> GeoJSON FeatureCollection of that unit's polygons (DuckDB over parquet)

GET /map -> static MapLibre page that calls /report and /units.

Auth: every endpoint except /healthz and /map (and the /docs pages) needs an
API key in the X-API-Key header (ngmdb/api/auth.py; keys from
ngmdb/api_keys.py). Data endpoints go on the `api` router, which requires
one; the app refuses to start if any other route lacks it.

GET /coverage[?dataset_id=] -> per-dataset unit-code join coverage (#7).
    Only served with ENABLE_COVERAGE_ENDPOINT=1.

Deployment settings (env, see docs/deploy.md): DUCKDB_MEMORY_LIMIT,
REPORT_MAX_AREA_KM2, ENABLE_COVERAGE_ENDPOINT.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import duckdb
from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query, Security
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine, text

from ngmdb.api.auth import LOOKUP_SQL, ApiKeys, require_api_key, unprotected_routes
from ngmdb.api.queries import CATALOG_SQL, COVERAGE_SQL
from ngmdb.api.search import (
    DESCRIPTION_SOURCES, MAX_LIMIT, UNIT_LOOKUP_SQL, UnitSearch,
    bbox_area_km2, build_features_sql, build_units_sql, parse_bbox, snippet_html,
)
from ngmdb.duckdb_s3 import configure_s3


load_dotenv()

# A blank `AWS_PROFILE=` in .env (as docs/deploy.md has it, for the instance
# role) arrives as an empty string, and botocore takes that as a profile named
# "": ProfileNotFound at startup. Unset it so boto3 and DuckDB's AWS SDK use
# their default credential chain.
if os.environ.get("AWS_PROFILE") == "":
    del os.environ["AWS_PROFILE"]

CONNECTION = os.getenv("CONNECTION_STRING")
BUCKET = os.getenv("BUCKET_NAME")
AWS_PROFILE = os.getenv("AWS_PROFILE")
AWS_REGION = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "us-east-1"

if not (CONNECTION and BUCKET):
    raise RuntimeError("CONNECTION_STRING and BUCKET_NAME env vars are required")

# DuckDB's own default is 80% of the machine's RAM, which leaves too little for
# Python on a small server. Any DuckDB size string ("1GB", "1500MB").
DUCKDB_MEMORY_LIMIT = os.getenv("DUCKDB_MEMORY_LIMIT") or None
# /report returns every polygon in the bbox as GeoJSON with no limit (#101).
# A 914 km² box over Boston is 8,095 polygons and 71 MB, and the process peaked
# at 1.6 GB. 0 = no cap.
REPORT_MAX_AREA_KM2 = float(os.getenv("REPORT_MAX_AREA_KM2") or 1000)
# /coverage computes the unit_join_coverage view on every call, about a
# minute of Postgres time on the full corpus, so it is off unless asked for.
ENABLE_COVERAGE_ENDPOINT = (os.getenv("ENABLE_COVERAGE_ENDPOINT", "").strip().lower()
                            in ("1", "true", "yes"))


def _duckdb_connect() -> duckdb.DuckDBPyConnection:
    config = {"memory_limit": DUCKDB_MEMORY_LIMIT} if DUCKDB_MEMORY_LIMIT else {}
    con = duckdb.connect(database=":memory:", config=config)
    con.execute("INSTALL spatial; LOAD spatial;")
    configure_s3(con, profile=AWS_PROFILE, region=AWS_REGION)
    return con


engine = create_engine(CONNECTION)
# Shared by every request. FastAPI runs sync endpoints in a threadpool, and a
# DuckDB connection refuses a second concurrent call (ResourceInUseException),
# so queries go through _duck_query, which uses a cursor per call. Cursors
# share this instance's loaded extensions and S3 secret.
duck = _duckdb_connect()


def _duck_query(sql: str, params: list[Any]) -> list[tuple]:
    with duck.cursor() as cur:
        return cur.execute(sql, params).fetchall()

def _lookup_key(key_hash: str) -> str | None:
    with engine.connect() as conn:
        return conn.execute(text(LOOKUP_SQL), {"key_hash": key_hash}).scalar()


app = FastAPI(title="NGMDB bbox report")
app.state.api_keys = ApiKeys(_lookup_key)

# Every data endpoint goes on `api`, which requires an API key. Only these
# paths may go without one; startup fails if any other route does.
PUBLIC_PATHS = {"/healthz", "/map"}
api = APIRouter(dependencies=[Security(require_api_key)])

_static_dir = Path(__file__).parent / "static"
if _static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")


def _validate_bbox(minx, miny, maxx, maxy):
    if not (-180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90):
        raise HTTPException(400, "invalid bbox")


def _features_for(urls: list[str], minx, miny, maxx, maxy) -> dict[str, list[dict]]:
    if not urls:
        return {}
    unions = []
    params: list[Any] = []
    for url in urls:
        unions.append("""
            SELECT ? AS s3_key,
                   source_layer,
                   attrs,
                   ST_AsGeoJSON(geom) AS geom_json
              FROM read_parquet(?)
             WHERE ST_Intersects(geom, ST_MakeEnvelope(?, ?, ?, ?))
        """)
        params.extend([url, url, minx, miny, maxx, maxy])
    sql = " UNION ALL ".join(unions)
    rows = _duck_query(sql, params)

    out: dict[str, list[dict]] = {}
    for s3_key, source_layer, attrs, geom_json in rows:
        try:
            attrs_obj = json.loads(attrs) if isinstance(attrs, str) else (attrs or {})
        except Exception:
            attrs_obj = {"_raw": attrs}
        out.setdefault(s3_key, []).append({
            "source_layer": source_layer,
            "attrs": attrs_obj,
            "geometry": json.loads(geom_json) if geom_json else None,
        })
    return out


@api.get("/report")
def report(
    minx: float = Query(...),
    miny: float = Query(...),
    maxx: float = Query(...),
    maxy: float = Query(...),
    classification: str | None = Query(None),
):
    _validate_bbox(minx, miny, maxx, maxy)
    area = bbox_area_km2(minx, miny, maxx, maxy)
    if REPORT_MAX_AREA_KM2 > 0 and area > REPORT_MAX_AREA_KM2:
        raise HTTPException(400, f"bbox covers {area:,.0f} km²; /report accepts up to "
                                 f"{REPORT_MAX_AREA_KM2:,.0f} km². Draw a smaller box.")

    clause = ""
    params = {"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy}
    if classification:
        if classification not in {"surficial", "bedrock", "mixed", "other"}:
            raise HTTPException(400, "invalid classification")
        clause = "AND classification = :classification"
        params["classification"] = classification

    sql = CATALOG_SQL.format(classification_clause=clause)
    with engine.connect() as conn:
        catalog = conn.execute(text(sql), params).mappings().all()

    if not catalog:
        return {"bbox": [minx, miny, maxx, maxy], "datasets": []}

    urls_by_key = {f"s3://{BUCKET}/{r['s3_feature_key']}": r for r in catalog}
    features_by_key = _features_for(list(urls_by_key.keys()), minx, miny, maxx, maxy)

    datasets = []
    for url, r in urls_by_key.items():
        feats_raw = features_by_key.get(url, [])
        unit_col = r["unit_column"]
        feats = []
        for f in feats_raw:
            attrs = f["attrs"] or {}
            unit_label = attrs.get(unit_col) if unit_col else None
            feats.append({
                "unit_label": unit_label,
                "source_layer": f["source_layer"],
                "attrs": attrs,
                "geometry": f["geometry"],
            })
        if not feats:
            continue
        datasets.append({
            "id": r["id"],
            "title": r["title"],
            "authors": r["authors"],
            "publisher": r["publisher"],
            "series": r["series"],
            "publication_date": r["publication_date"],
            "map_scale": r["map_scale"],
            "classification": r["classification"],
            "source_url": r["source_url"],
            "unit_column": unit_col,
            "feature_count_in_bbox": len(feats),
            "features": feats,
        })

    return {"bbox": [minx, miny, maxx, maxy], "datasets": datasets}


def coverage(dataset_id: list[str] | None = Query(None)):
    """Rows of the unit_join_coverage view, worst match rate first."""
    where = "WHERE c.dataset_id::text = ANY(:ids)" if dataset_id else ""
    with engine.connect() as conn:
        rows = conn.execute(text(COVERAGE_SQL.format(where=where)),
                            {"ids": dataset_id or []}).mappings().all()
    return {"datasets": [{**r, "unmatched_codes": list(r["unmatched_codes"] or [])}
                         for r in rows]}


if ENABLE_COVERAGE_ENDPOINT:
    api.get("/coverage")(coverage)


def _bbox_or_400(bbox, minx, miny, maxx, maxy):
    try:
        return parse_bbox(bbox, minx, miny, maxx, maxy)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@api.get("/units")
def search_units(
    q: str = Query(..., min_length=1, max_length=500,
                   description="websearch_to_tsquery syntax: words, \"phrases\", or, -not"),
    bbox: str | None = Query(None, description="minx,miny,maxx,maxy (EPSG:4326)"),
    minx: float | None = Query(None),
    miny: float | None = Query(None),
    maxx: float | None = Query(None),
    maxy: float | None = Query(None),
    geomaterial: str | None = Query(None, max_length=200,
                                    description="case-insensitive substring of GeMS GeoMaterial"),
    source: list[str] = Query([], description="restrict to these description_source values"),
    min_confidence: float | None = Query(None, ge=0, le=1),
    fuzzy: bool = Query(False, description="also match unit names by trigram similarity"),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
):
    box = _bbox_or_400(bbox, minx, miny, maxx, maxy)
    bad = [s for s in source if s not in DESCRIPTION_SOURCES]
    if bad:
        raise HTTPException(400, f"unknown source: {', '.join(bad)}")

    sql, params = build_units_sql(UnitSearch(
        q=q, bbox=box, geomaterial=geomaterial, sources=source,
        min_confidence=min_confidence, fuzzy=fuzzy, limit=limit, offset=offset,
    ))
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()

    units = [{
        "id": r["id"],
        "unit_code": r["unit_code_raw"],
        "unit_code_norm": r["unit_code_norm"],
        "name": r["name"],
        "full_name": r["full_name"],
        "age": r["age_text"],
        "geomaterial": r["geomaterial"],
        "rank": float(r["rank"]),
        "snippet_html": snippet_html(r["snippet"]),
        "description_source": r["description_source"],
        "extraction_confidence": r["extraction_confidence"],
        "has_features": r["has_features"],
        "dataset": {
            "id": r["dataset_id"],
            "title": r["title"],
            "authors": r["authors"],
            "publisher": r["publisher"],
            "series": r["series"],
            "publication_date": r["publication_date"],
            "map_scale": r["map_scale"],
            "classification": r["classification"],
            "source_url": r["source_url"],
        },
    } for r in rows]
    return {"q": q, "bbox": list(box) if box else None,
            "limit": limit, "offset": offset, "units": units}


def _parquet_has_column(url: str, column: str) -> bool:
    cols = _duck_query("DESCRIBE SELECT * FROM read_parquet(?)", [url])
    return any(c[0] == column for c in cols)


@api.get("/units/{unit_id}/features")
def unit_features(
    unit_id: str,
    bbox: str | None = Query(None),
    minx: float | None = Query(None),
    miny: float | None = Query(None),
    maxx: float | None = Query(None),
    maxy: float | None = Query(None),
    limit: int = Query(5000, ge=1, le=50000),
):
    box = _bbox_or_400(bbox, minx, miny, maxx, maxy)
    try:
        uuid.UUID(unit_id)
    except ValueError:
        raise HTTPException(404, "unit not found") from None
    with engine.connect() as conn:
        u = conn.execute(text(UNIT_LOOKUP_SQL), {"id": unit_id}).mappings().first()
    if u is None or u["unit_code_norm"] is None:
        raise HTTPException(404, "unit not found")
    if not u["s3_feature_key"]:
        raise HTTPException(409, "dataset has no ingested features")

    url = f"s3://{BUCKET}/{u['s3_feature_key']}"
    has_norm = _parquet_has_column(url, "unit_code_norm")
    if not has_norm and not u["unit_column"]:
        raise HTTPException(409, "dataset has no unit_column; run tag_unit_columns.py")
    sql, params = build_features_sql(url, u["unit_column"], u["unit_code_norm"],
                                     box, has_norm, limit)
    rows = _duck_query(sql, params)

    features = []
    for source_layer, attrs, geom_json in rows:
        try:
            attrs_obj = json.loads(attrs) if isinstance(attrs, str) else (attrs or {})
        except Exception:
            attrs_obj = {"_raw": attrs}
        features.append({
            "type": "Feature",
            "geometry": json.loads(geom_json) if geom_json else None,
            "properties": {"unit_id": u["id"], "dataset_id": u["dataset_id"],
                           "unit_code": u["unit_code_norm"],
                           "source_layer": source_layer, "attrs": attrs_obj},
        })
    return {"type": "FeatureCollection", "unit_id": u["id"],
            "dataset_id": u["dataset_id"], "unit_code": u["unit_code_norm"],
            "truncated": len(features) >= limit, "features": features}


@app.get("/map")
def map_page():
    from fastapi.responses import FileResponse
    p = _static_dir / "map.html"
    if not p.exists():
        raise HTTPException(404, "map.html not present")
    return FileResponse(p)


@app.get("/healthz")
def healthz():
    return {"ok": True}


app.include_router(api)

if _open := unprotected_routes(app.routes, PUBLIC_PATHS):
    raise RuntimeError(f"routes without API-key auth: {', '.join(_open)}. "
                       "Put them on the `api` router, or add them to PUBLIC_PATHS.")
