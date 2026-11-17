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

GET /coverage[?dataset_id=] -> per-dataset unit-code join coverage (#7)
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import boto3
import duckdb
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine, text

from ngmdb.api.queries import CATALOG_SQL, COVERAGE_SQL
from ngmdb.api.search import (
    DESCRIPTION_SOURCES, MAX_LIMIT, UNIT_LOOKUP_SQL, UnitSearch,
    build_features_sql, build_units_sql, parse_bbox, snippet_html,
)


load_dotenv()

CONNECTION = os.getenv("CONNECTION_STRING")
BUCKET = os.getenv("BUCKET_NAME")
AWS_PROFILE = os.getenv("AWS_PROFILE")
AWS_REGION = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "us-east-1"

if not (CONNECTION and BUCKET):
    raise RuntimeError("CONNECTION_STRING and BUCKET_NAME env vars are required")


def _duckdb_connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(database=":memory:")
    con.execute("INSTALL httpfs; LOAD httpfs;")
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute(f"SET s3_region='{AWS_REGION}';")

    # Resolve creds through boto3 so AWS_PROFILE works the same as the workers.
    session = boto3.Session(profile_name=AWS_PROFILE) if AWS_PROFILE else boto3.Session()
    creds = session.get_credentials()
    if creds is not None:
        frozen = creds.get_frozen_credentials()
        con.execute(f"SET s3_access_key_id='{frozen.access_key}';")
        con.execute(f"SET s3_secret_access_key='{frozen.secret_key}';")
        if frozen.token:
            con.execute(f"SET s3_session_token='{frozen.token}';")
    return con


engine = create_engine(CONNECTION)
duck = _duckdb_connect()

app = FastAPI(title="NGMDB bbox report")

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
    rows = duck.execute(sql, params).fetchall()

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


@app.get("/report")
def report(
    minx: float = Query(...),
    miny: float = Query(...),
    maxx: float = Query(...),
    maxy: float = Query(...),
    classification: str | None = Query(None),
):
    _validate_bbox(minx, miny, maxx, maxy)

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


@app.get("/coverage")
def coverage(dataset_id: list[str] | None = Query(None)):
    """Rows of the unit_join_coverage view, worst match rate first."""
    where = "WHERE c.dataset_id::text = ANY(:ids)" if dataset_id else ""
    with engine.connect() as conn:
        rows = conn.execute(text(COVERAGE_SQL.format(where=where)),
                            {"ids": dataset_id or []}).mappings().all()
    return {"datasets": [{**r, "unmatched_codes": list(r["unmatched_codes"] or [])}
                         for r in rows]}


def _bbox_or_400(bbox, minx, miny, maxx, maxy):
    try:
        return parse_bbox(bbox, minx, miny, maxx, maxy)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/units")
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
    cols = duck.execute("DESCRIBE SELECT * FROM read_parquet(?)", [url]).fetchall()
    return any(c[0] == column for c in cols)


@app.get("/units/{unit_id}/features")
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
    rows = duck.execute(sql, params).fetchall()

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
