"""Bbox report API.

GET /report?minx=&miny=&maxx=&maxy=&classification=
    -> { bbox, datasets: [ { id, title, ..., features: [ { unit_label, attrs, geometry } ] } ] }

Flow:
  1. Postgres filter on Dataset.bbox_* → candidate dataset rows + s3 keys
  2. DuckDB over the union of candidate parquets, ST_Intersects with the bbox
  3. Regroup features by dataset_id, merge with Postgres metadata, return JSON

GET /units?q=&bbox=|minx..maxy&geomaterial=&source=&min_confidence=&fuzzy=&synonyms=&limit=
    -> full-text search over map unit descriptions (issue #11)
GET /units/{id}/features?bbox=|minx..maxy
    -> GeoJSON FeatureCollection of that unit's polygons (DuckDB over parquet,
       filtered by the feature codes feature_unit_codes ties to the unit, #7)

GET /map -> static MapLibre page that calls /report and /units.

Auth: every endpoint except /healthz and /map (and the /docs pages) needs an
API key in the X-API-Key header (rocktalk/api/auth.py; keys from
rocktalk/api_keys.py). Data endpoints go on the `api` router, which requires
one; the app refuses to start if any other route lacks it.

GET /coverage[?dataset_id=] -> per-dataset unit-code join coverage (#7).
    Only served with ENABLE_COVERAGE_ENDPOINT=1.

OpenAPI: /openapi.json, browsable at /docs and /redoc. Response shapes are
the models in rocktalk/api/models.py. A copy is committed at docs/openapi.json;
regenerate it with `uv run python -m rocktalk.api.openapi` after changing an
endpoint (tests/test_openapi.py fails until you do).

Postgres and DuckDB are set up when the app starts (lifespan), not at import,
so the app and its spec load without a database or credentials.

Deployment settings (env, see docs/deploy.md): DUCKDB_MEMORY_LIMIT,
REPORT_MAX_AREA_KM2, ENABLE_COVERAGE_ENDPOINT.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import duckdb
from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query, Security
from fastapi import Path as PathParam
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine, create_engine, text

from rocktalk.api.auth import LOOKUP_SQL, ApiKeys, require_api_key, unprotected_routes
from rocktalk.api.models import (
    Classification, Coverage, DescriptionSource, Error, Health, Report,
    UnitFeatureCollection, UnitSearchResults,
)
from rocktalk.api.queries import CATALOG_SQL, COVERAGE_SQL
from rocktalk.api.search import (
    FEATURE_CODES_SQL, MAX_LIMIT, UNIT_CODES_SQL, UNIT_LOOKUP_SQL, FeatureCode, UnitSearch,
    bbox_area_km2, build_features_sql, build_units_sql, group_feature_codes,
    locate_unit_features, parse_bbox, snippet_html,
)
from rocktalk.duckdb_s3 import configure_s3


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


# Both set by lifespan() when the app starts.
engine: Engine
# Shared by every request. FastAPI runs sync endpoints in a threadpool, and a
# DuckDB connection refuses a second concurrent call (ResourceInUseException),
# so queries go through _duck_query, which uses a cursor per call. Cursors
# share this instance's loaded extensions and S3 secret.
duck: duckdb.DuckDBPyConnection


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    global engine, duck
    if not (CONNECTION and BUCKET):
        raise RuntimeError("CONNECTION_STRING and BUCKET_NAME env vars are required")
    engine = create_engine(CONNECTION)
    duck = _duckdb_connect()
    try:
        yield
    finally:
        duck.close()
        engine.dispose()


def _duck_query(sql: str, params: list[Any]) -> list[tuple]:
    with duck.cursor() as cur:
        return cur.execute(sql, params).fetchall()

def _lookup_key(key_hash: str) -> str | None:
    with engine.connect() as conn:
        return conn.execute(text(LOOKUP_SQL), {"key_hash": key_hash}).scalar()


DESCRIPTION = """\
Geologic map data from the USGS National Geologic Map Database and state
geological surveys: the map polygons in a bounding box, and full-text search
over map unit descriptions.

Coordinates are EPSG:4326 longitude/latitude in degrees, and geometries are
GeoJSON. Every endpoint except `/healthz` needs an API key in the
`X-API-Key` header.
"""

TAGS = [
    {"name": "report", "description": "Map features in a bounding box"},
    {"name": "units", "description": "Search map unit descriptions, and fetch a unit's polygons"},
    {"name": "coverage", "description": "How well feature unit codes join to map units (#7)"},
    {"name": "health"},
]


def _operation_id(route: APIRoute) -> str:
    """The endpoint function's name, for readable generated clients
    (`search_units`, not `search_units_units_get`)."""
    return route.name


app = FastAPI(
    title="RockTalk",
    version="0.1.0",
    description=DESCRIPTION,
    openapi_tags=TAGS,
    generate_unique_id_function=_operation_id,
    lifespan=lifespan,
)
app.state.api_keys = ApiKeys(_lookup_key)

# Every data endpoint goes on `api`, which requires an API key. Only these
# paths may go without one; startup fails if any other route does.
PUBLIC_PATHS = {"/healthz", "/map"}
api = APIRouter(
    dependencies=[Security(require_api_key)],
    responses={401: {"model": Error, "description": "Missing, invalid or revoked API key"}},
)

BAD_REQUEST = {400: {"model": Error, "description": "Invalid bounding box"}}
BBOX_DESCRIPTION = ("Bounding box as `minx,miny,maxx,maxy`. Instead of `bbox`, "
                    "you can give `minx`, `miny`, `maxx` and `maxy` separately.")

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


@api.get(
    "/report", response_model=Report, tags=["report"],
    summary="Map features in a bounding box",
    responses={400: {"model": Error, "description":
                     "Invalid bounding box, or one larger than the server's area cap"}},
)
def report(
    minx: float = Query(..., description="West edge, -180 to 180"),
    miny: float = Query(..., description="South edge, -90 to 90"),
    maxx: float = Query(..., description="East edge; greater than minx"),
    maxy: float = Query(..., description="North edge; greater than miny"),
    classification: Classification | None = Query(
        None, description="Only datasets mapped as this kind of geology"),
):
    """Every feature, with its attributes and geometry, from each ingested
    dataset that has features intersecting the box.

    Responses carry full geometry and can run to tens of megabytes, so the
    server caps the box's area (1,000 km² by default) and answers a 400
    above it.
    """
    _validate_bbox(minx, miny, maxx, maxy)
    area = bbox_area_km2(minx, miny, maxx, maxy)
    if REPORT_MAX_AREA_KM2 > 0 and area > REPORT_MAX_AREA_KM2:
        raise HTTPException(400, f"bbox covers {area:,.0f} km²; /report accepts up to "
                                 f"{REPORT_MAX_AREA_KM2:,.0f} km². Draw a smaller box.")

    clause = ""
    params = {"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy}
    if classification:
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


def coverage(dataset_id: list[str] | None = Query(
        None, description="Only these datasets. Repeat the parameter for several.")):
    """Unit-code join coverage for each ingested dataset, worst match rate
    first. Slow: it computes the coverage view over the whole corpus, so the
    server only serves it when ENABLE_COVERAGE_ENDPOINT is set."""
    where = "WHERE c.dataset_id::text = ANY(:ids)" if dataset_id else ""
    with engine.connect() as conn:
        rows = conn.execute(text(COVERAGE_SQL.format(where=where)),
                            {"ids": dataset_id or []}).mappings().all()
    return {"datasets": [{**r, "unmatched_codes": list(r["unmatched_codes"] or [])}
                         for r in rows]}


if ENABLE_COVERAGE_ENDPOINT:
    api.get("/coverage", response_model=Coverage, tags=["coverage"],
            summary="Unit-code join coverage per dataset")(coverage)


def _bbox_or_400(bbox, minx, miny, maxx, maxy):
    try:
        return parse_bbox(bbox, minx, miny, maxx, maxy)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@api.get(
    "/units", response_model=UnitSearchResults, tags=["units"],
    summary="Search map unit descriptions", responses=BAD_REQUEST,
)
def search_units(
    q: str = Query(..., min_length=1, max_length=500,
                   description="Search terms in web-search syntax: words, \"quoted phrases\", "
                               "`or`, and `-word` to exclude. English stemming applies.",
                   examples=["glacial till"]),
    bbox: str | None = Query(None, description=BBOX_DESCRIPTION, examples=["-112,33,-111,34"]),
    minx: float | None = Query(None),
    miny: float | None = Query(None),
    maxx: float | None = Query(None),
    maxy: float | None = Query(None),
    geomaterial: str | None = Query(
        None, max_length=200,
        description="Case-insensitive substring of the unit's lithology: the source's own "
                    "term, or the GeMS GeoMaterial it was harmonised to"),
    source: list[DescriptionSource] = Query(
        [], description="Only descriptions from these sources. Repeat the parameter for several."),
    min_confidence: float | None = Query(
        None, ge=0, le=1, description="Drop machine-extracted descriptions below this "
                                      "confidence. Curated descriptions always pass."),
    fuzzy: bool = Query(False, description="Also match unit names by trigram similarity, "
                                           "which tolerates typos"),
    synonyms: bool = Query(True, description="Also match geologic synonyms and spelling "
                                             "variants: alluvium and alluvial, till and "
                                             "diamicton, gray and grey. False matches only "
                                             "the words given."),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
):
    """Units whose descriptions match `q`, most relevant first. Only units
    from ingested datasets are searched, and only the most trusted
    description of each. With a bbox, only datasets whose extent overlaps
    it."""
    box = _bbox_or_400(bbox, minx, miny, maxx, maxy)

    sql, params = build_units_sql(UnitSearch(
        q=q, bbox=box, geomaterial=geomaterial, sources=source,
        min_confidence=min_confidence, fuzzy=fuzzy, synonyms=synonyms,
        limit=limit, offset=offset,
    ))
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
        codes = _feature_codes(conn, [r["dataset_id"] for r in rows])

    units = []
    for r in rows:
        found = locate_unit_features(codes, r["dataset_id"], r["unit_code_norm"],
                                     has_parquet=r["has_parquet"],
                                     dataset_unit_column=r["unit_column"])
        feature_count = found.count if found else 0
        units.append({
            "id": r["id"],
            "unit_code": r["unit_code_raw"],
            "unit_code_norm": r["unit_code_norm"],
            "name": r["name"],
            "full_name": r["full_name"],
            "age": r["age_text"],
            "geomaterial": r["geomaterial"],
            "geomaterial_std": r["geomaterial_std"],
            "rank": float(r["rank"]),
            "snippet_html": snippet_html(r["snippet"]),
            "description_source": r["description_source"],
            "extraction_confidence": r["extraction_confidence"],
            "has_features": found is not None and feature_count != 0,
            "feature_count": feature_count,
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
        })
    return {"q": q, "bbox": list(box) if box else None,
            "limit": limit, "offset": offset, "units": units}


def _feature_codes(conn, dataset_ids: list[str]) -> dict[str, dict[str, list[FeatureCode]]]:
    """search.group_feature_codes for these datasets."""
    if not dataset_ids:
        return {}
    p = {"ids": sorted(set(dataset_ids))}
    feature_rows = conn.execute(text(FEATURE_CODES_SQL), p).mappings().all()
    unit_rows = conn.execute(text(UNIT_CODES_SQL), p).mappings().all()
    return group_feature_codes(feature_rows, unit_rows)


@api.get(
    "/units/{unit_id}/features", response_model=UnitFeatureCollection, tags=["units"],
    summary="A map unit's polygons",
    responses={**BAD_REQUEST,
               404: {"model": Error, "description": "No such unit"},
               409: {"model": Error, "description":
                     "The unit's dataset has no features, or no way to tell their units apart"}},
)
def unit_features(
    unit_id: str = PathParam(..., description="A unit `id` from `/units`",
                             json_schema_extra={"format": "uuid"}),
    bbox: str | None = Query(None, description=BBOX_DESCRIPTION),
    minx: float | None = Query(None),
    miny: float | None = Query(None),
    maxx: float | None = Query(None),
    maxy: float | None = Query(None),
    limit: int = Query(5000, ge=1, le=50000),
):
    """The features of one map unit as a GeoJSON FeatureCollection, from the
    unit's own dataset. `truncated` says whether `limit` cut them short.

    A unit's features are those labelled with its code, also queried
    (`Qal?`), as part of a composite label (`Qal/Tb`), or in another letter
    case when no other unit has the code that way."""
    box = _bbox_or_400(bbox, minx, miny, maxx, maxy)
    try:
        uuid.UUID(unit_id)
    except ValueError:
        raise HTTPException(404, "unit not found") from None
    with engine.connect() as conn:
        u = conn.execute(text(UNIT_LOOKUP_SQL), {"id": unit_id}).mappings().first()
        if u is None or u["unit_code_norm"] is None:
            raise HTTPException(404, "unit not found")
        if not u["has_parquet"]:
            raise HTTPException(409, "dataset has no ingested features")
        found = locate_unit_features(_feature_codes(conn, [u["dataset_id"]]),
                                     u["dataset_id"], u["unit_code_norm"],
                                     has_parquet=True, dataset_unit_column=u["unit_column"])
    if found is None:
        raise HTTPException(409, "dataset has no unit_column; run tag_unit_columns.py")

    rows = []
    if found.raw_codes:  # none: nothing on the map has this unit's code
        url = f"s3://{BUCKET}/{u['s3_feature_key']}"
        sql, params = build_features_sql(url, found.unit_column, found.raw_codes, box, limit)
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


app.include_router(api)


# A page for people, not part of the API.
@app.get("/map", include_in_schema=False)
def map_page():
    from fastapi.responses import FileResponse
    p = _static_dir / "map.html"
    if not p.exists():
        raise HTTPException(404, "map.html not present")
    return FileResponse(p)


@app.get("/healthz", response_model=Health, tags=["health"], summary="Liveness check")
def healthz():
    """Answers as soon as the app is up, without touching the database.
    Needs no API key."""
    return {"ok": True}


if _open := unprotected_routes(app.routes, PUBLIC_PATHS):
    raise RuntimeError(f"routes without API-key auth: {', '.join(_open)}. "
                       "Put them on the `api` router, or add them to PUBLIC_PATHS.")
