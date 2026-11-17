"""Bbox report API.

GET /report?minx=&miny=&maxx=&maxy=&classification=
    -> { bbox, datasets: [ { id, title, ..., features: [ { unit_label, attrs, geometry } ] } ] }

Flow:
  1. Postgres filter on Dataset.bbox_* → candidate dataset rows + s3 keys
  2. DuckDB over the union of candidate parquets, ST_Intersects with the bbox
  3. Regroup features by dataset_id, merge with Postgres metadata, return JSON

GET /map -> static MapLibre page that calls /report.

GET /coverage[?dataset_id=] -> per-dataset unit-code join coverage (#7)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import boto3
import duckdb
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine, text

from ngmdb.api.queries import CATALOG_SQL, COVERAGE_SQL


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
