"""Bbox report API.

The map draws polygons from pre-built vector tiles (PMTiles, built by
rocktalk/publish/build_tiles.py, #101); these endpoints answer questions about them.

Paths: the API is served under /api (API_PREFIX), because the web app takes
/ (#191). Each endpoint below is also answered at its old path, without the
prefix and outside the spec, while clients move over. /tiles stays at the root:
in production CloudFront serves it from S3 (#183), and the app asks for it
there in development too.

GET /report?minx=&miny=&maxx=&maxy=&classification=&geometry=
    -> { bbox, datasets: [ { id, title, ..., feature_count_in_bbox, units: [...] } ],
         unit_groups: [ the units on several of those maps, each once ] }
    Counts and unit codes, no geometry, unless geometry=true (then a much
    smaller area cap applies).

Flow (rocktalk/api/bbox_report.py, which the report worker runs too, #186):
  1. Postgres filter on Dataset.bbox_* → candidate dataset rows + s3 keys
  2. DuckDB over the union of candidate parquets, ST_Intersects with the bbox
     (the parquets' bbox covering column lets it skip most row groups)
  3. Regroup by dataset, name the unit codes from map_unit, return JSON

POST /reports, GET /reports/{id}, GET /reports -> report jobs
    (rocktalk/api/reports.py, #185): the same report, recorded in the
    `report` table, run by the Lambda worker off the report queue (#186) on
    the release being served, and downloaded from S3.

GET /features/at?lon=&lat=&dataset_id=&tolerance=
    -> the features under a clicked point, with attrs and their map unit
GET /tiles/<release>/features.pmtiles, /tiles/features.pmtiles (Range
    requests) -> the map's vector tiles: a data release's archive, or the
    pipeline's own while no release is current. In production CloudFront
    serves /tiles/* from the bucket and never asks the API; these routes
    answer the same paths, from a local archive or the bucket, for
    development (rocktalk/api/tiles.py). No credentials. Not in the OpenAPI spec.
GET /tiles/<release>/{datasets,vocab}.json, /tiles/<release>/units/<dataset>.json
    (and the same without <release>) -> the static files beside the archive
    (docs/tile_schema.md), likewise public, likewise for development.
POST /session/tiles -> sets the signed cookies CloudFront wants on /tiles/*
    when the tiles need a login (rocktalk/api/tile_cookies.py, #184); 204 when
    they don't, which is the default: the tiles are public.

GET /units?q=&bbox=|minx..maxy&geomaterial=&source=&min_confidence=&fuzzy=&synonyms=&collapse=
          &max_thickness_m=&environment=&hazard=&limit=
    -> full-text search over map unit descriptions (issue #11); a unit mapped
       on several neighbouring maps is one hit, with the others in `group` (#222).
       Each hit carries its record where it has one (#236): thickness,
       deposition, hazards, age and lithology from its description
GET /units/{id}/features?bbox=|minx..maxy
    -> GeoJSON FeatureCollection of that unit's polygons (DuckDB over parquet,
       filtered by the feature codes feature_unit_codes ties to the unit, #7)
GET /units/{id}/extent -> the bounding box of those polygons

GET /me -> who the request's login token or API key belongs to.

GET /release -> the data release being served (#192), and where its tiles are.
    Public, like the tiles: the map reads it before anyone signs in.

POST /api/mcp -> the Model Context Protocol server (rocktalk/api/mcp_server.py):
    the data as tools for an MCP client. Same credentials as the data
    endpoints.

GET /healthz -> liveness: the process is up (Docker's health check uses it)
GET /readyz -> readiness: Postgres and S3 answer, 503 if not (rocktalk/api/ready.py);
    Route 53's health check watches it and emails on failure (#194)

Data releases: the data endpoints and the tiles read a published snapshot
(rocktalk/publish/publish_release.py), not the tables and parquets the pipeline is
writing. Each request resolves the current release once (cached for
RELEASE_TTL_S, rocktalk/api/releases.py) and every Postgres transaction it
opens puts that release's schema first in its search_path. The release's
dataset rows point at its own copies of the parquets, and its tiles have
their own path, which GET /release gives as `tiles_url`. Every JSON response
carries the release's id (`release`), and every data response the
X-Data-Release header. Before any release has been published, the API reads
the pipeline's tables as it always did. API keys, /coverage and /readyz
always read the pipeline's schema.

Auth: every endpoint except /healthz, /readyz and the tiles (and the
/api/docs pages) needs a login token (`Authorization: Bearer`, from the
identity provider) or an API key (X-API-Key, from rocktalk/ops/api_keys.py);
rocktalk/api/auth.py checks both. A user's first request with a token creates
its app_user row. Data endpoints go on the `api` router, which requires
credentials; the app refuses to start if any other route lacks them.

GET /coverage[?dataset_id=] -> per-dataset unit-code join coverage (#7).
    Only served with ENABLE_COVERAGE_ENDPOINT=1.

OpenAPI: /api/openapi.json, browsable at /api/docs and /api/redoc. Response shapes are
the models in rocktalk/api/models.py. A copy is committed at docs/openapi.json;
regenerate it with `uv run python -m rocktalk.api.openapi` after changing an
endpoint (tests/test_openapi.py fails until you do).

Postgres and DuckDB are set up when the app starts (lifespan), not at import,
so the app and its spec load without a database or credentials.

Deployment settings (env, see docs/deploy.md): AUTH_ISSUER, AUTH_AUDIENCE, SITE_URL,
REPORT_QUEUE_URL, REPORT_REUSE_HOURS, REPORT_URL_EXPIRES_S, REPORT_JOB_GIVE_UP_S,
REPORT_JOB_MAX_AREA_KM2, REPORT_JOB_SUMMARY_MAX_AREA_KM2,
DUCKDB_MEMORY_LIMIT, REPORT_MAX_AREA_KM2, REPORT_SUMMARY_MAX_AREA_KM2,
ENABLE_COVERAGE_ENDPOINT, TILES_KEY, TILES_PATH, TILES_KEY_PAIR_ID,
TILES_SIGNING_KEY, TILES_COOKIE_RESOURCE, TILES_COOKIE_TTL_S, DATA_RELEASE;
FEATURES_BASE_URL for development.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import duckdb
from botocore.config import Config as BotoConfig
from dotenv import load_dotenv
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    Security,
)
from fastapi import Path as PathParam
from fastapi.responses import RedirectResponse
from fastapi.routing import APIRoute
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.pool import NullPool

from rocktalk.api.auth import (
    LOOKUP_SQL,
    READINESS_PROBES,
    USER_CREATE_SQL,
    USER_LOOKUP_SQL,
    ApiKeys,
    Principal,
    TokenVerifier,
    Users,
    require_principal,
    unprotected_routes,
)
from rocktalk.api.mcp_server import mount as mount_mcp
from rocktalk.api.catalog import (
    borrowed_descriptions,
    catalog,
    code_units,
    dataset_info,
    description_from,
    feature_codes,
    unit_info,
    with_borrowed,
)
from rocktalk.api.features import (
    CoveringCache,
    FeatureFile,
    build_features_at_sql,
    build_unit_extent_sql,
    nearest_per_file,
    query_feature_files,
)
from rocktalk.api.models import (
    Classification,
    Coverage,
    DataRelease,
    DescriptionSource,
    Environment,
    Error,
    FeaturesAt,
    HazardType,
    Health,
    Me,
    Ready,
    Report,
    TileSession,
    UnitExtent,
    UnitFeatureCollection,
    UnitSearchResults,
)
from rocktalk.api.queries import COVERAGE_SQL
from rocktalk.api.ready import Readiness
from rocktalk.api.report_job import caps_from_env
from rocktalk.api.report_store import ReportStore
from rocktalk.api.reports import ReportQueue, S3Results, make_router, s3_client
from rocktalk.api.releases import (
    BY_ID_SQL,
    CURRENT_SQL,
    LIVE,
    RELEASE_TTL_S,
    SEARCH_PATH_SQL,
    TABLE_EXISTS_SQL,
    STATIC_FILES,
    UNITS_DIR,
    CurrentRelease,
    Release,
    ReleaseMissing,
    check_release_id,
    release_from_row,
    tiles_key_for,
)
from rocktalk.api.bbox_report import (
    ReportError,
    build_report,
    check_area,
    db_groups,
    db_units,
    parse_attrs,
    validate_bbox,
)
from rocktalk.api.search import (
    MAX_LIMIT,
    UNIT_DETAIL_COLUMNS,
    UNIT_LOOKUP_SQL,
    UnitSearch,
    build_features_sql,
    build_snippets_sql,
    build_tsquery_sql,
    build_units_sql,
    locate_unit_features,
    parse_bbox,
    snippet_html,
    text_snippet_html,
    unit_record,
    units_of_code,
)
from rocktalk.api.unit_groups import (
    GroupTables,
    GroupTablesCache,
    canonical_units,
    group_dict,
    load_groups,
    lookup_groups,
    member_details,
)
from rocktalk.api.tile_cookies import set_cookies, signer_from_env
from rocktalk.api.tiles import (
    CACHE_CONTROL,
    DEFAULT_TILES_KEY,
    MAX_RANGE_BYTES,
    RangeNotSatisfiable,
    Tilesets,
    TilesNotFound,
    parse_range,
    response_headers,
    tilesets_from_env,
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
# /report?geometry=true returns every polygon in the bbox as GeoJSON with no
# limit. A 914 km² box over Boston is 8,095 polygons and 71 MB, and the
# process peaked at 1.6 GB. 0 = no cap.
REPORT_MAX_AREA_KM2 = float(os.getenv("REPORT_MAX_AREA_KM2") or 1000)
# Without geometry /report returns counts per unit code (#101), so the box
# can be state-sized; what it costs is reading the parquets' row groups in
# the box (see docs/deploy.md). 0 = no cap.
REPORT_SUMMARY_MAX_AREA_KM2 = float(os.getenv("REPORT_SUMMARY_MAX_AREA_KM2") or 250_000)
# /features/at reads at most this many datasets' parquets.
FEATURES_AT_MAX_DATASETS = 50
# Where the feature parquets are read from, for development against a local
# copy (a directory laid out like the bucket: features/dataset_id=<id>/...).
FEATURES_BASE_URL = (os.getenv("FEATURES_BASE_URL") or "").rstrip("/") or None
# /coverage computes the unit_join_coverage view on every call, about a
# minute of Postgres time on the full corpus, so it is off unless asked for.
ENABLE_COVERAGE_ENDPOINT = os.getenv(
    "ENABLE_COVERAGE_ENDPOINT", ""
).strip().lower() in ("1", "true", "yes")
# Login tokens (#188): the identity provider's issuer URL, exactly as its
# tokens' `iss` has it, and the app client ids a token may be for
# (comma-separated). Terraform sets both from the Cognito user pool
# (terraform/auth.tf). Without AUTH_ISSUER only API keys are accepted.
AUTH_ISSUER = (os.getenv("AUTH_ISSUER") or "").strip() or None
AUTH_AUDIENCE = [
    a.strip() for a in (os.getenv("AUTH_AUDIENCE") or "").split(",") if a.strip()
]
# The origin people reach the site at, such as https://rocktalk.example.org
# (not SITE_ADDRESS, the box's own name behind the CDN). With it and
# AUTH_ISSUER, an MCP client can find out where to log in (mcp_server.py).
SITE_URL = (os.getenv("SITE_URL") or "").strip().rstrip("/") or None
# Signs the cookies for /tiles/* when CloudFront serves the tiles and they
# need a login (rocktalk/api/tile_cookies.py, #184). None: they don't.
tile_signer = signer_from_env()
# Which data release to serve (#192): unset serves the current one, `live`
# the pipeline's own tables (to see unpublished work in development), and a
# release id that release, current or not.
DATA_RELEASE = (os.getenv("DATA_RELEASE") or "").strip() or None
if DATA_RELEASE and DATA_RELEASE != "live":
    check_release_id(DATA_RELEASE)
# The tile archive of the pipeline's own tables, which GET /release points
# the map at while no release is current.
TILES_KEY = os.getenv("TILES_KEY") or DEFAULT_TILES_KEY
# Report jobs (#185, rocktalk/api/reports.py). The queue the Lambda worker
# reads (terraform/report_worker.tf); unset, POST /reports answers 503.
REPORT_QUEUE_URL = (os.getenv("REPORT_QUEUE_URL") or "").strip() or None
# A done report is reused for an identical one: at any age when it names a
# data release, and within this many hours of finishing when it doesn't
# (the pipeline's live tables). 0 = never, then.
REPORT_REUSE_HOURS = float(os.getenv("REPORT_REUSE_HOURS") or 24)
# How long a done report's presigned download link lasts.
REPORT_URL_EXPIRES_S = int(os.getenv("REPORT_URL_EXPIRES_S") or 900)
# A job still queued or running this long after it was submitted is shown as
# failed: the worker was killed every time it tried, and the queue gave up on
# it. More than the worker's attempts × the queue's visibility timeout
# (2 × 960 s by default).
REPORT_JOB_GIVE_UP_S = float(os.getenv("REPORT_JOB_GIVE_UP_S") or 3600)


def _duckdb_connect() -> duckdb.DuckDBPyConnection:
    config = {"memory_limit": DUCKDB_MEMORY_LIMIT} if DUCKDB_MEMORY_LIMIT else {}
    con = duckdb.connect(database=":memory:", config=config)
    con.execute("INSTALL spatial; LOAD spatial;")
    configure_s3(con, profile=AWS_PROFILE, region=AWS_REGION)
    return con


# All four set by lifespan() when the app starts.
engine: Engine
# The map's PMTiles archives, one per data release (rocktalk/api/tiles.py).
tilesets: Tilesets
# Shared by every request. FastAPI runs sync endpoints in a threadpool, and a
# DuckDB connection refuses a second concurrent call (ResourceInUseException),
# so queries go through _duck_query, which uses a cursor per call. Cursors
# share this instance's loaded extensions and S3 secret.
duck: duckdb.DuckDBPyConnection
# What /readyz runs (rocktalk/api/ready.py).
readiness: Readiness


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    global engine, duck, tilesets, readiness
    if not (CONNECTION and BUCKET):
        raise RuntimeError("CONNECTION_STRING and BUCKET_NAME env vars are required")
    engine = create_engine(CONNECTION)
    duck = _duckdb_connect()
    tilesets = tilesets_from_env(_s3_client, BUCKET)
    readiness = Readiness(_readiness_checks())
    session = (
        boto3.Session(profile_name=AWS_PROFILE) if AWS_PROFILE else boto3.Session()
    )
    app.state.reports = ReportStore(
        engine,
        reuse_max_age=timedelta(hours=REPORT_REUSE_HOURS),
        give_up_after=timedelta(seconds=REPORT_JOB_GIVE_UP_S),
    )
    app.state.report_results = S3Results(
        s3_client(session, AWS_REGION), BUCKET, url_expires_s=REPORT_URL_EXPIRES_S
    )
    app.state.report_queue = (
        ReportQueue(session.client("sqs", region_name=AWS_REGION), REPORT_QUEUE_URL)
        if REPORT_QUEUE_URL
        else None
    )
    try:
        # The MCP server's requests run in this task group (mcp_server.py).
        async with mcp.session_manager.run():
            yield
    finally:
        duck.close()
        engine.dispose()


def _readiness_checks() -> dict[str, Callable[[], object]]:
    """/readyz's checks. Each gets its own connection or client with short
    timeouts, not the shared ones: a probe must neither wait behind a busy
    pool nor sit through boto3's minute-long default timeouts and retries."""
    # A new connection per probe (one per Readiness ttl): it proves the API can
    # still connect and log in, and a hung connection isn't kept for the next.
    db = create_engine(
        CONNECTION, poolclass=NullPool, connect_args={"connect_timeout": 2}
    )
    session = (
        boto3.Session(profile_name=AWS_PROFILE) if AWS_PROFILE else boto3.Session()
    )
    s3 = session.client(
        "s3",
        region_name=AWS_REGION,
        config=BotoConfig(
            connect_timeout=1,
            read_timeout=1,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )

    # The credential lookups every authenticated request runs (auth.py).
    def postgres():
        with db.connect() as conn:
            for sql, params in READINESS_PROBES:
                conn.execute(text(sql), params).all()

    # The tile archive's metadata: the instance role can read it, and it is
    # in the bucket whenever the map works. Without s3:ListBucket, a missing
    # key answers 403 like a credentials problem, and fails the check alike.
    def s3_bucket():
        s3.head_object(Bucket=BUCKET, Key=TILES_KEY)

    return {"postgres": postgres, "s3": s3_bucket}


def _s3_client():
    session = (
        boto3.Session(profile_name=AWS_PROFILE) if AWS_PROFILE else boto3.Session()
    )
    # The map asks for a dozen tiles at once; boto3's default pool is 10.
    return session.client(
        "s3", region_name=AWS_REGION, config=BotoConfig(max_pool_connections=32)
    )


def _duck_query(sql: str, params: list[Any]) -> list[tuple]:
    with duck.cursor() as cur:
        return cur.execute(sql, params).fetchall()


# Which parquets have the bbox covering column (rocktalk/api/features.py).
_covering = CoveringCache()


def _query_files(
    files: list[FeatureFile], build: Callable[[list[FeatureFile]], tuple[str, list]]
) -> list[tuple]:
    return query_feature_files(files, build, _duck_query, _covering)


def _feature_url(key: str) -> str:
    return f"{FEATURES_BASE_URL or f's3://{BUCKET}'}/{key}"


def _lookup_key(key_hash: str) -> Principal | None:
    with engine.connect() as conn:
        row = conn.execute(text(LOOKUP_SQL), {"key_hash": key_hash}).mappings().first()
    return Principal(**row) if row else None


def _lookup_user(issuer: str, subject: str) -> Principal | None:
    with engine.connect() as conn:
        row = (
            conn.execute(text(USER_LOOKUP_SQL), {"issuer": issuer, "subject": subject})
            .mappings()
            .first()
        )
    return Principal(**row) if row else None


def _create_user(issuer: str, subject: str, email: str | None) -> Principal:
    ident = {"issuer": issuer, "subject": subject}
    with engine.begin() as conn:
        # rocktalk_api's transactions are read-only unless they say otherwise
        # (deploy/api_role.sql), and app_user is the one table it may insert into.
        conn.execute(text("SET TRANSACTION READ WRITE"))
        conn.execute(text(USER_CREATE_SQL), {**ident, "email": email})
        row = conn.execute(text(USER_LOOKUP_SQL), ident).mappings().one()
    return Principal(**row)


def _lookup_release() -> Release:
    """The release to serve: DATA_RELEASE's, else the current one. The
    pipeline's tables (LIVE) only before any release has been made current,
    or before migration 023, or with DATA_RELEASE=live."""
    if DATA_RELEASE == "live":
        return LIVE
    with engine.connect() as conn:
        if not conn.execute(text(TABLE_EXISTS_SQL)).scalar():
            if DATA_RELEASE:
                raise ReleaseMissing(
                    f"DATA_RELEASE={DATA_RELEASE}, but there is no data_release "
                    "table: apply migration 023"
                )
            return LIVE
        if DATA_RELEASE:
            row = conn.execute(text(BY_ID_SQL), {"id": DATA_RELEASE}).mappings().first()
            if row is None:
                raise ReleaseMissing(
                    f"DATA_RELEASE={DATA_RELEASE}: no such ready release"
                )
        else:
            row = conn.execute(text(CURRENT_SQL)).mappings().first()
            if row is None:
                return LIVE
    return release_from_row(row)


def current_release(request: Request, response: Response) -> Release:
    """The data release this request reads, resolved once per request so
    that all of its queries see the same one, even across a switch."""
    try:
        rel = request.app.state.release.get()
    except ReleaseMissing as e:
        raise HTTPException(
            503, f"the data release to serve isn't available: {e}"
        ) from None
    if rel.id:
        response.headers["X-Data-Release"] = rel.id
    return rel


@contextmanager
def _db(rel: Release) -> Iterator[Connection]:
    """A connection whose transaction reads `rel`'s tables: its schema goes
    first in the search_path until the transaction ends, which it does when
    the block does (nothing here commits)."""
    with engine.connect() as conn:
        if (
            rel.schema
            and conn.execute(
                text(SEARCH_PATH_SQL), {"schema": rel.schema, "is_local": True}
            ).first()
            is None
        ):
            raise HTTPException(
                503, f"data release {rel.id}: its schema {rel.schema} is gone"
            )
        yield conn


# Which unit-group tables each data release has (rocktalk/api/unit_groups.py).
_group_tables = GroupTablesCache(ttl=RELEASE_TTL_S)


def _groups_in(rel: Release, conn: Connection) -> GroupTables:
    """The group tables `rel` has, on a connection `_db(rel)` opened."""
    return _group_tables.get(rel.id, conn)


DESCRIPTION = """\
Geologic map data from the USGS National Geologic Map Database and state
geological surveys: what the maps in a bounding box hold, the features at a
point, and full-text search over map unit descriptions.

Coordinates are EPSG:4326 longitude/latitude in degrees, and geometries are
GeoJSON.

Every endpoint except `/api/healthz` and `/api/readyz` needs credentials:
either a login token, as `Authorization: Bearer <access token>` from
RockTalk's login, or an API key in the `X-API-Key` header. A user's first
request with a token creates their account; `/api/me` says who the
credentials belong to.

`/report` answers inline. A report you want to keep, or one too big to wait
for, goes to `POST /reports`: poll `GET /reports/{id}` until it's done, then
download the result from its `download_url`, a short-lived link that needs no
credentials.

The polygons themselves are served as vector tiles: a PMTiles archive at
`/tiles/<release>/features.pmtiles` (`GET /api/release` gives the current
release's as `tiles_url`), read with HTTP range requests and no credentials.
Its `geology` layer has every polygon with `dataset_id`, `unit_code`,
`classification`, `geomaterial_key` (GeMS GeoMaterial hierarchy key),
`age_min_ma`, `age_max_ma` and, for a unit its publisher mapped on several
neighbouring maps, `unit_group` (`/units`' and `/features/at`'s `group.id`);
its `datasets` layer has each map's outline.

A unit mapped on several neighbouring maps (a unit group) is one `/units`
hit, and `/report` lists it once in `unit_groups`, its features summed.
Where the tiles need a login, call `POST /api/session/tiles` first: it sets
the signed cookies the range requests need.

Answers come from a published release of the data, which changes only when a
new one is published. Every JSON response names the release that answered
in its `release` field, the tiles have it in their path, and `/release`
describes it.
"""

TAGS = [
    {"name": "report", "description": "Map features in a bounding box"},
    {
        "name": "reports",
        "description": "Report jobs: submit a report, poll it, download the result",
    },
    {"name": "features", "description": "The features at a point"},
    {
        "name": "units",
        "description": "Search map unit descriptions, and fetch a unit's polygons",
    },
    {
        "name": "coverage",
        "description": "How well feature unit codes join to map units (#7)",
    },
    {"name": "account", "description": "Who the credentials belong to"},
    {"name": "tiles", "description": "Access to the map's vector tiles"},
    {
        "name": "release",
        "description": "Which published snapshot of the data is served",
    },
    {"name": "health"},
]


def _operation_id(route: APIRoute) -> str:
    """The endpoint function's name, for readable generated clients
    (`search_units`, not `search_units_units_get`)."""
    return route.name


# Every API path starts with this; the web app (#191) takes the rest of the site.
API_PREFIX = "/api"
# Where the docs pages and the spec were before API_PREFIX. They redirect.
OLD_DOCS_PATHS = {"/docs", "/redoc", "/openapi.json"}

app = FastAPI(
    title="RockTalk",
    version="0.1.0",
    description=DESCRIPTION,
    openapi_tags=TAGS,
    generate_unique_id_function=_operation_id,
    lifespan=lifespan,
    openapi_url=f"{API_PREFIX}/openapi.json",
    docs_url=f"{API_PREFIX}/docs",
    redoc_url=f"{API_PREFIX}/redoc",
    swagger_ui_oauth2_redirect_url=f"{API_PREFIX}/docs/oauth2-redirect",
)
app.state.api_keys = ApiKeys(_lookup_key)
# Fetches nothing until the first token arrives, so the app and its spec still
# load offline.
app.state.tokens = TokenVerifier(AUTH_ISSUER, AUTH_AUDIENCE) if AUTH_ISSUER else None
app.state.users = Users(_lookup_user, _create_user)
app.state.release = CurrentRelease(
    _lookup_release, ttl=float(os.getenv("RELEASE_TTL_S") or RELEASE_TTL_S)
)
# The largest boxes a report job takes: the worker's caps (report_job.Caps),
# checked here too, so a box over them is a 400 rather than a failed job.
app.state.report_caps = caps_from_env()
# Set by lifespan; None here so the spec and tests load without it.
app.state.report_queue = None

# Every data endpoint goes on `api`, which requires a login token or an API
# key. Only these paths may go without; startup fails if any other route does.
# The tiles are public, as CloudFront serves them (#183), and so is /release,
# which says where they are: anyone can explore the map without signing in.
PUBLIC_PATHS = {
    f"{API_PREFIX}/healthz",
    "/healthz",
    f"{API_PREFIX}/readyz",
    "/readyz",
    f"{API_PREFIX}/release",
    "/release",
    "/tiles/features.pmtiles",
    "/tiles/{release_id}/features.pmtiles",
    "/tiles/units/{dataset_id}.json",
    "/tiles/{name}.json",
    "/tiles/{release_id}/units/{dataset_id}.json",
    "/tiles/{release_id}/{name}.json",
    *OLD_DOCS_PATHS,
}
api = APIRouter(
    dependencies=[Security(require_principal)],
    responses={
        401: {
            "model": Error,
            "description": "Missing credentials, an invalid or expired login token, "
            "or an invalid or revoked API key",
        },
        503: {
            "model": Error,
            "description": "The identity provider's signing keys can't be fetched, so login "
            "tokens can't be checked. API keys still work.",
        },
    },
)

BAD_REQUEST = {400: {"model": Error, "description": "Invalid bounding box"}}
BBOX_DESCRIPTION = (
    "Bounding box as `minx,miny,maxx,maxy`. Instead of `bbox`, "
    "you can give `minx`, `miny`, `maxx` and `maxy` separately."
)


def _validate_bbox(minx, miny, maxx, maxy):
    try:
        validate_bbox(minx, miny, maxx, maxy)
    except ReportError as e:
        raise HTTPException(400, str(e)) from None


def _catalog(
    rel: Release,
    box: tuple[float, float, float, float],
    classification: str | None = None,
    dataset_ids: list[str] | None = None,
) -> list:
    """Ingested datasets whose extent overlaps the box, in `rel`."""
    with _db(rel) as conn:
        return catalog(
            conn, box, classification=classification, dataset_ids=dataset_ids
        )


@api.get(
    "/report",
    response_model=Report,
    response_model_exclude_unset=True,
    tags=["report"],
    summary="What the maps in a bounding box hold",
    responses={
        400: {
            "model": Error,
            "description": "Invalid bounding box, or one larger than the server's area cap",
        }
    },
)
def report(
    minx: float = Query(..., description="West edge, -180 to 180"),
    miny: float = Query(..., description="South edge, -90 to 90"),
    maxx: float = Query(..., description="East edge; greater than minx"),
    maxy: float = Query(..., description="North edge; greater than miny"),
    classification: Classification | None = Query(
        None, description="Only datasets mapped as this kind of geology"
    ),
    geometry: bool = Query(
        False,
        description="Also return every feature in the box with its attributes and "
        "GeoJSON geometry. Responses can then run to tens of megabytes, "
        "so a much smaller area cap applies (1,000 km² by default).",
    ),
    rel: Release = Depends(current_release),
):
    """Each ingested dataset with features intersecting the box: how many,
    and which unit codes they carry, with the map unit each code belongs to.

    The map draws the polygons from the vector tiles, so by default no
    geometry is returned and the box can be state-sized (250,000 km² by
    default). Above the server's cap for the request, the answer is a 400.
    """
    _validate_bbox(minx, miny, maxx, maxy)
    box = (minx, miny, maxx, maxy)
    try:
        check_area(
            box,
            geometry,
            max_area_km2=REPORT_MAX_AREA_KM2,
            summary_max_area_km2=REPORT_SUMMARY_MAX_AREA_KM2,
        )
    except ReportError as e:
        raise HTTPException(400, str(e)) from None
    return build_report(
        box,
        classification=classification,
        geometry=geometry,
        catalog=lambda b, cls: _catalog(rel, b, classification=cls),
        query_files=_query_files,
        feature_url=_feature_url,
        units=db_units(lambda: _db(rel)),
        groups=db_groups(lambda: _db(rel)),
        release=rel.id,
    )


@api.get(
    "/features/at",
    response_model=FeaturesAt,
    tags=["features"],
    summary="The features at a point",
    responses={400: {"model": Error, "description": "Invalid dataset id"}},
)
def features_at(
    lon: float = Query(..., ge=-180, le=180),
    lat: float = Query(..., ge=-90, le=90),
    dataset_id: list[str] = Query(
        [],
        description="Only these datasets, answered in this order. Repeat the parameter "
        "for several. Without it, every dataset whose extent holds the point "
        f"(the first {FEATURES_AT_MAX_DATASETS}).",
    ),
    tolerance: float = Query(
        0,
        ge=0,
        le=0.01,
        description="Degrees. When no polygon of a dataset holds the point, the nearest one "
        "within this distance answers instead: the map's tiles are simplified, "
        "so a click near an edge can land just outside the real polygon.",
    ),
    limit: int = Query(5, ge=1, le=50, description="Most features per dataset"),
    rel: Release = Depends(current_release),
):
    """Each dataset's features that hold the point, with their source
    attributes and the map unit they belong to. The tiles carry each unit's
    keyword fields (and its description, where the source's terms allow),
    but not the source attributes: this gives those."""
    for d in dataset_id:
        try:
            uuid.UUID(d)
        except ValueError:
            raise HTTPException(400, f"invalid dataset_id: {d}") from None
    box = (
        max(-180.0, lon - tolerance),
        max(-90.0, lat - tolerance),
        min(180.0, lon + tolerance),
        min(90.0, lat + tolerance),
    )
    out = {
        "lon": lon,
        "lat": lat,
        "tolerance": tolerance,
        "features": [],
        "release": rel.id,
    }
    catalog = _catalog(rel, box, dataset_ids=dataset_id or None)
    if dataset_id:
        order = {d.lower(): i for i, d in reversed(list(enumerate(dataset_id)))}
        catalog = sorted(catalog, key=lambda r: order.get(r["id"], len(order)))
    else:  # most detailed first: the smallest extent
        catalog = sorted(
            catalog,
            key=lambda r: (
                (r["bbox_maxx"] - r["bbox_minx"]) * (r["bbox_maxy"] - r["bbox_miny"])
            ),
        )
    catalog = catalog[:FEATURES_AT_MAX_DATASETS]
    if not catalog:
        return out

    by_url = {_feature_url(r["s3_feature_key"]): r for r in catalog}
    files = [FeatureFile(url, r["unit_column"]) for url, r in by_url.items()]
    rows = _query_files(
        files, lambda fs: build_features_at_sql(fs, lon, lat, tolerance)
    )
    nearest = nearest_per_file(rows, limit)
    if not nearest:
        return out

    ids = [by_url[u]["id"] for u in nearest]
    with _db(rel) as conn:
        code_map, norms = code_units(conn, ids)
        units = {
            (by_url[url]["id"], code): units_of_code(
                code_map, by_url[url]["id"], code, norms.get(by_url[url]["id"], set())
            )
            for url, rs in nearest.items()
            for _, _, _, code, _ in rs
        }
        info = unit_info(
            conn, ids, [us[0] for us in units.values() if us], extra=UNIT_DETAIL_COLUMNS
        )
        borrowed = borrowed_descriptions(conn, ids)
        named = {(ds, us[0]) for (ds, _), us in units.items() if us}
        groups = lookup_groups(conn, named, _groups_in(rel, conn))
        codes, members = member_details(conn, groups.groups.values())

    for url in by_url:  # catalog order
        r = by_url[url]
        for _, layer, attrs, code, distance in nearest.get(url, []):
            us = units[(r["id"], code)]
            # A code with no description here may borrow the same unit's
            # from a neighboring map (#224).
            u = with_borrowed(
                info.get((r["id"], us[0])) if us else None,
                borrowed.for_code(r["id"], code),
            )
            out["features"].append(
                {
                    "dataset": {**dataset_info(r), "unit_column": r["unit_column"]},
                    "source_layer": layer,
                    "unit_code": code,
                    "unit": {
                        "id": u["id"],
                        "unit_code_norm": u["unit_code_norm"],
                        "name": u["name"],
                        "full_name": u["full_name"],
                        "age": u["age_text"],
                        "geomaterial": u["geomaterial"],
                        "geomaterial_std": u["geomaterial_std"],
                        "description": u["description"],
                        "description_source": u["description_source"],
                        "description_from": u["description_from"],
                        "group": (
                            _group_of(groups, codes, members, (r["id"], us[0]))
                            if us
                            else None
                        ),
                    }
                    if u
                    else None,
                    "distance": float(distance),
                    "attrs": parse_attrs(attrs),
                }
            )
    return out


def _group_of(groups, codes, members, key):
    g = groups.get(key)
    return group_dict(g, codes, members, first=key) if g else None


def coverage(
    dataset_id: list[str] | None = Query(
        None, description="Only these datasets. Repeat the parameter for several."
    ),
):
    """Unit-code join coverage for each ingested dataset, worst match rate
    first. Slow: it computes the coverage view over the whole corpus, so the
    server only serves it when ENABLE_COVERAGE_ENDPOINT is set. It reads the
    pipeline's tables, not the data release: it's a tool for the pipeline."""
    where = "WHERE c.dataset_id::text = ANY(:ids)" if dataset_id else ""
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(COVERAGE_SQL.format(where=where)), {"ids": dataset_id or []}
            )
            .mappings()
            .all()
        )
    return {
        "datasets": [
            {**r, "unmatched_codes": list(r["unmatched_codes"] or [])} for r in rows
        ]
    }


if ENABLE_COVERAGE_ENDPOINT:
    api.get(
        "/coverage",
        response_model=Coverage,
        tags=["coverage"],
        summary="Unit-code join coverage per dataset",
    )(coverage)


def _bbox_or_400(bbox, minx, miny, maxx, maxy):
    try:
        return parse_bbox(bbox, minx, miny, maxx, maxy)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@api.get(
    "/units",
    response_model=UnitSearchResults,
    tags=["units"],
    summary="Search map unit descriptions",
    responses=BAD_REQUEST,
)
def search_units(
    q: str = Query(
        ...,
        min_length=1,
        max_length=500,
        description='Search terms in web-search syntax: words, "quoted phrases", '
        "`or`, and `-word` to exclude. English stemming applies.",
        examples=["glacial till"],
    ),
    bbox: str | None = Query(
        None, description=BBOX_DESCRIPTION, examples=["-112,33,-111,34"]
    ),
    minx: float | None = Query(None),
    miny: float | None = Query(None),
    maxx: float | None = Query(None),
    maxy: float | None = Query(None),
    geomaterial: str | None = Query(
        None,
        max_length=200,
        description="Case-insensitive substring of the unit's lithology: the source's own "
        "term, or the GeMS GeoMaterial it was harmonised to",
    ),
    source: list[DescriptionSource] = Query(
        [],
        description="Only descriptions from these sources. Repeat the parameter for several.",
    ),
    min_confidence: float | None = Query(
        None,
        ge=0,
        le=1,
        description="Drop machine-extracted descriptions below this "
        "confidence. Curated descriptions always pass.",
    ),
    fuzzy: bool = Query(
        False,
        description="Also match unit names by trigram similarity, "
        "which tolerates typos",
    ),
    synonyms: bool = Query(
        True,
        description="Also match geologic synonyms and spelling "
        "variants: alluvium and alluvial, till and "
        "diamicton, gray and grey. False matches only "
        "the words given.",
    ),
    collapse: bool = Query(
        True,
        description="One hit per unit: a unit that a publisher "
        "mapped on several neighbouring maps comes back "
        "once, with the others in `group`. False lists "
        "the unit on each map as its own hit.",
    ),
    max_thickness_m: float | None = Query(
        None,
        ge=0,
        description="Only units whose record says they are at most this many "
        "metres thick (`record.thickness.max_m`). Units with no "
        "record, or no upper bound on their thickness, are left out.",
    ),
    environment: list[Environment] = Query(
        [],
        description="Only units whose record names one of these depositional "
        "environments. Repeat the parameter for several.",
    ),
    hazard: list[HazardType] = Query(
        [],
        description="Only units whose record names one of these hazards. Repeat the "
        "parameter for several.",
    ),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    rel: Release = Depends(current_release),
):
    """Units whose descriptions match `q`, most relevant first. Only units
    from ingested datasets are searched, and only the most trusted
    description of each. With a bbox, only datasets whose extent overlaps
    it.

    A unit that one publisher mapped on several neighbouring maps is one hit
    (unless `collapse=false`): the map whose unit matched best, with the
    unit's other maps in `group`. Its snippet comes from the cleanest copy
    of its description (`text_unit_id`).

    Each hit carries its `record` where it has one: thickness, deposition,
    hazards, age and lithology read from its description (#236), which
    `max_thickness_m`, `environment` and `hazard` filter on."""
    box = _bbox_or_400(bbox, minx, miny, maxx, maxy)

    search = UnitSearch(
        q=q,
        bbox=box,
        geomaterial=geomaterial,
        sources=source,
        min_confidence=min_confidence,
        fuzzy=fuzzy,
        synonyms=synonyms,
        limit=limit,
        offset=offset,
        collapse=collapse,
        max_thickness_m=max_thickness_m,
        environments=list(environment),
        hazards=list(hazard),
    )
    with _db(rel) as conn:
        tables = _groups_in(rel, conn)
        tsq_sql, tsq_params = build_tsquery_sql(search)
        tsquery = conn.execute(text(tsq_sql), tsq_params).one().tsquery
        sql, params = build_units_sql(
            search,
            tsquery,
            groups=tables.groups,
            no_description=tables.no_description,
            records=tables.records,
            search_table=tables.search_table,
        )
        rows = conn.execute(text(sql), params).mappings().all()
        groups = load_groups(
            conn, {r["group_id"] for r in rows if r["group_id"] is not None}
        )
        keys = [
            (r["dataset_id"], r["unit_code_norm"])
            for r in rows
            if r["group_id"] in groups
        ]
        texts = {}
        if tables.canonical and keys:
            own = {(r["dataset_id"], r["unit_code_norm"]): r["id"] for r in rows}
            other = {
                k: c
                for k, c in canonical_units(conn, keys, tables.numbers_differ).items()
                if c != own[k]
            }
            if (
                other
            ):  # the canonical copy is another row: its snippet, for the same query
                snip_sql, snip_params = build_snippets_sql(tsquery, other.values())
                by_id = {
                    t["id"]: t
                    for t in conn.execute(text(snip_sql), snip_params).mappings()
                }
                texts = {k: by_id[c] for k, c in other.items() if c in by_id}
        codes, members = member_details(conn, groups.values())
        codes = {
            **codes,
            **feature_codes(
                conn, [r["dataset_id"] for r in rows if r["dataset_id"] not in codes]
            ),
        }
        # A hit found by its name, with no description here, may borrow
        # the same unit's from a neighboring map (#224).
        borrowed = borrowed_descriptions(
            conn, [r["dataset_id"] for r in rows if not r["described"]]
        )

    units = []
    for r in rows:
        key = (r["dataset_id"], r["unit_code_norm"])
        found = locate_unit_features(
            codes,
            r["dataset_id"],
            r["unit_code_norm"],
            has_parquet=r["has_parquet"],
            dataset_unit_column=r["unit_column"],
        )
        feature_count = found.count if found else 0
        b = None if r["described"] else borrowed.by_norm.get(key)
        # Shown text: a borrowed description where the hit has none of its
        # own (#224), else its text's canonical copy (#221), else its own.
        t = texts.get(key) or {
            "id": r["id"],
            "snippet": r["snippet"],
            "description_source": r["description_source"],
            "extraction_confidence": r["extraction_confidence"],
        }
        g = groups.get(r["group_id"]) if r["group_id"] is not None else None
        units.append(
            {
                "id": r["id"],
                "unit_code": r["unit_code_raw"],
                "unit_code_norm": r["unit_code_norm"],
                "name": r["name"],
                "full_name": r["full_name"],
                "age": r["age_text"],
                "geomaterial": r["geomaterial"],
                "geomaterial_std": r["geomaterial_std"],
                "rank": float(r["rank"]),
                "snippet_html": (
                    text_snippet_html(b["description"])
                    if b
                    else snippet_html(t["snippet"])
                ),
                "description_source": b["description_source"]
                if b
                else t["description_source"],
                "description_from": description_from(b) if b else None,
                "extraction_confidence": t["extraction_confidence"],
                "text_unit_id": b["unit_id"] if b else t["id"],
                "group": group_dict(g, codes, members, first=key) if g else None,
                "record": unit_record(r),
                "has_features": found is not None and feature_count != 0,
                "feature_count": feature_count,
                "feature_codes": list(found.raw_codes) if found else [],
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
            }
        )
    return {
        "q": q,
        "bbox": list(box) if box else None,
        "collapse": collapse,
        "limit": limit,
        "offset": offset,
        "units": units,
        "release": rel.id,
    }


@api.get(
    "/units/{unit_id}/features",
    response_model=UnitFeatureCollection,
    tags=["units"],
    summary="A map unit's polygons",
    responses={
        **BAD_REQUEST,
        404: {"model": Error, "description": "No such unit"},
        409: {
            "model": Error,
            "description": "The unit's dataset has no features, or no way to tell their units apart",
        },
    },
)
def unit_features(
    unit_id: str = PathParam(
        ...,
        description="A unit `id` from `/units`",
        json_schema_extra={"format": "uuid"},
    ),
    bbox: str | None = Query(None, description=BBOX_DESCRIPTION),
    minx: float | None = Query(None),
    miny: float | None = Query(None),
    maxx: float | None = Query(None),
    maxy: float | None = Query(None),
    limit: int = Query(5000, ge=1, le=50000),
    rel: Release = Depends(current_release),
):
    """The features of one map unit as a GeoJSON FeatureCollection, from the
    unit's own dataset. `truncated` says whether `limit` cut them short.

    A unit's features are those labelled with its code, also queried
    (`Qal?`), as part of a composite label (`Qal/Tb`), or in another letter
    case when no other unit has the code that way."""
    box = _bbox_or_400(bbox, minx, miny, maxx, maxy)
    u, found = _unit_and_codes(rel, unit_id)

    rows = []
    if (
        found.raw_codes and found.unit_column
    ):  # none: nothing on the map has this unit's code
        rows = _query_files(
            [FeatureFile(_feature_url(u["s3_feature_key"]), found.unit_column)],
            lambda fs: build_features_sql(
                fs[0].url,
                found.unit_column,
                found.raw_codes,
                box,
                limit,
                has_covering=fs[0].has_covering,
            ),
        )

    features = []
    for source_layer, attrs, geom_json in rows:
        features.append(
            {
                "type": "Feature",
                "geometry": json.loads(geom_json) if geom_json else None,
                "properties": {
                    "unit_id": u["id"],
                    "dataset_id": u["dataset_id"],
                    "unit_code": u["unit_code_norm"],
                    "source_layer": source_layer,
                    "attrs": parse_attrs(attrs),
                },
            }
        )
    return {
        "type": "FeatureCollection",
        "unit_id": u["id"],
        "dataset_id": u["dataset_id"],
        "unit_code": u["unit_code_norm"],
        "truncated": len(features) >= limit,
        "features": features,
        "release": rel.id,
    }


UNIT_ERRORS = {
    404: {"model": Error, "description": "No such unit"},
    409: {
        "model": Error,
        "description": "The unit's dataset has no features, or no way to tell their units apart",
    },
}


def _unit_and_codes(rel: Release, unit_id: str):
    """The unit's row and where its polygons are (search.locate_unit_features),
    or the 404 / 409 that /units/{id}/features documents."""
    try:
        uuid.UUID(unit_id)
    except ValueError:
        raise HTTPException(404, "unit not found") from None
    with _db(rel) as conn:
        u = conn.execute(text(UNIT_LOOKUP_SQL), {"id": unit_id}).mappings().first()
        if u is None or u["unit_code_norm"] is None:
            raise HTTPException(404, "unit not found")
        if not u["has_parquet"]:
            raise HTTPException(409, "dataset has no ingested features")
        found = locate_unit_features(
            feature_codes(conn, [u["dataset_id"]]),
            u["dataset_id"],
            u["unit_code_norm"],
            has_parquet=True,
            dataset_unit_column=u["unit_column"],
        )
    if found is None:
        raise HTTPException(409, "dataset has no unit_column; run tag_unit_columns.py")
    return u, found


@api.get(
    "/units/{unit_id}/extent",
    response_model=UnitExtent,
    tags=["units"],
    summary="The extent of a map unit's polygons",
    responses=UNIT_ERRORS,
)
def unit_extent(
    unit_id: str = PathParam(
        ...,
        description="A unit `id` from `/units`",
        json_schema_extra={"format": "uuid"},
    ),
    rel: Release = Depends(current_release),
):
    """The bounding box of the polygons `/units/{unit_id}/features` would
    return, and how many there are, without their geometry. The map zooms to
    a unit with it."""
    u, found = _unit_and_codes(rel, unit_id)
    n, bbox = 0, None
    if found.raw_codes and found.unit_column:
        rows = _query_files(
            [FeatureFile(_feature_url(u["s3_feature_key"]), found.unit_column)],
            lambda fs: build_unit_extent_sql(fs[0], found.raw_codes),
        )
        n, *box = rows[0]
        if n:
            bbox = box
    return {
        "unit_id": u["id"],
        "dataset_id": u["dataset_id"],
        "unit_code": u["unit_code_norm"],
        "feature_count": n,
        "bbox": bbox,
        "release": rel.id,
    }


# The map's vector tiles (rocktalk/api/tiles.py), for development: in
# production CloudFront serves /tiles/* from the bucket and never asks the
# API (#183). These answer the same paths, each from the S3 key of the same
# name (or TILES_PATH's local file): a release's archive, and the pipeline's
# own. Public, as there. At the root, not under API_PREFIX. Binary, so not in
# the spec. A release's path never changes, so an open map keeps reading the
# release it started with; GET /release gives the current one's.
@app.get("/tiles/features.pmtiles", include_in_schema=False)
def map_tiles(range_header: str | None = Header(None, alias="Range")):
    return _tiles_response(None, range_header)


@app.get("/tiles/{release_id}/features.pmtiles", include_in_schema=False)
def release_tiles(
    release_id: str, range_header: str | None = Header(None, alias="Range")
):
    try:
        check_release_id(release_id)
    except ValueError:
        raise HTTPException(404, "no such data release") from None
    return _tiles_response(release_id, range_header)


# The static files beside an archive (docs/tile_schema.md): the same, for
# development. The units route comes first: "/tiles/units/x.json" would
# otherwise read as release "units".
_DATASET_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)


@app.get("/tiles/units/{dataset_id}.json", include_in_schema=False)
def map_units_file(dataset_id: str):
    return _static_response(None, _units_name(dataset_id))


@app.get("/tiles/{name}.json", include_in_schema=False)
def map_static_file(name: str):
    return _static_response(None, _static_name(name))


@app.get("/tiles/{release_id}/units/{dataset_id}.json", include_in_schema=False)
def release_units_file(release_id: str, dataset_id: str):
    return _static_response(_release_id(release_id), _units_name(dataset_id))


@app.get("/tiles/{release_id}/{name}.json", include_in_schema=False)
def release_static_file(release_id: str, name: str):
    return _static_response(_release_id(release_id), _static_name(name))


def _release_id(release_id: str) -> str:
    try:
        return check_release_id(release_id)
    except ValueError:
        raise HTTPException(404, "no such data release") from None


def _units_name(dataset_id: str) -> str:
    if not _DATASET_ID.fullmatch(dataset_id):
        raise HTTPException(404, "no such dataset")
    return f"{UNITS_DIR}/{dataset_id}.json"


def _static_name(name: str) -> str:
    if f"{name}.json" not in STATIC_FILES:
        raise HTTPException(404, "no such file beside the map tiles")
    return f"{name}.json"


def _static_response(release_id: str | None, name: str) -> Response:
    try:
        chunk = tilesets.static_file(
            tiles_key_for(release_id) if release_id else None, name
        ).read(0, MAX_RANGE_BYTES - 1)
    except (TilesNotFound, RangeNotSatisfiable):
        raise HTTPException(
            404, f"no {name} beside these map tiles (built before it, or not built)"
        ) from None
    headers = {"Cache-Control": CACHE_CONTROL} | (
        {"ETag": chunk.etag} if chunk.etag else {}
    )
    if chunk.data[:2] == b"\x1f\x8b":  # uploaded gzipped (build_tiles.upload_files)
        headers["Content-Encoding"] = "gzip"
    return Response(chunk.data, media_type="application/json", headers=headers)


def _tiles_response(release_id: str | None, range_header: str | None) -> Response:
    try:
        start, end = parse_range(range_header)
    except ValueError as e:
        raise HTTPException(416, str(e)) from None
    try:
        chunk = tilesets.for_key(
            tiles_key_for(release_id) if release_id else None
        ).read(start, end)
    except TilesNotFound:
        raise HTTPException(
            404,
            "the map tiles haven't been built, or the API can't read them: "
            "see docs/deploy.md, Map tiles",
        ) from None
    except RangeNotSatisfiable as e:
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{e.size}"}
            if e.size is not None
            else {},
        )
    headers = response_headers(chunk) | (
        {"X-Data-Release": release_id} if release_id else {}
    )
    return Response(
        chunk.data,
        status_code=206,
        media_type="application/octet-stream",
        headers=headers,
    )


@api.get(
    "/me", response_model=Me, tags=["account"], summary="Who the credentials belong to"
)
def me(principal: Principal = Depends(require_principal)):
    """The user a login token belongs to, or the API key that was sent and its
    owner, if it has one. The first request with a user's token creates their
    account, so this is also how a new user signs in to the API."""
    return asdict(principal)


@api.post(
    "/session/tiles",
    response_model=TileSession,
    tags=["tiles"],
    summary="Cookies for the map tiles",
    responses={204: {"description": "The tiles need no cookies here"}},
)
def tile_session(response: Response):
    """Where the map tiles need a login, CloudFront answers 403 to any tile
    request without three signed cookies: `CloudFront-Policy`,
    `CloudFront-Signature` and `CloudFront-Key-Pair-Id`. This sets them, for
    path `/tiles/` on this domain, so a browser sends them with the map's
    range requests by itself. Other clients can send the `cookies` from the
    response in a `Cookie` header.

    The cookies can't be revoked: they work until `expires_at`, a few hours
    away. Call again before then.

    A 204 means the tiles need no cookies here: they are public, which is
    the default."""
    if tile_signer is None:
        return Response(status_code=204)
    c = tile_signer.sign()
    set_cookies(response, c)
    response.headers["Cache-Control"] = "no-store"
    return {
        "expires_at": datetime.fromtimestamp(c.expires, UTC),
        "resource": c.resource,
        "cookies": c.values,
    }


# Endpoints that need no key. Like `api`, served under API_PREFIX and at the
# old paths; health checks on the box itself keep using /healthz.
public = APIRouter()


@public.get(
    "/release",
    response_model=DataRelease,
    tags=["release"],
    summary="The data release being served",
)
def data_release(rel: Release = Depends(current_release)):
    """Every data endpoint answers from one published snapshot of the data,
    a release, and says which in its `release` field. The pipeline's work
    reaches the API only when a new release is published.

    The map's tiles for the release are at `tiles_url`. Each release has its
    own, so a map should read this first, and again to pick up a new release.

    Needs no credentials: the map, its tiles and their static files are
    public, and this is how a map finds them."""
    return {
        "id": rel.id,
        "snapshot_at": rel.snapshot_at,
        "current_since": rel.current_since,
        "datasets": rel.stats.get("datasets"),
        "map_units": rel.stats.get("map_units"),
        "features": rel.stats.get("features"),
        "tiles_url": "/" + (rel.tiles_key or TILES_KEY),
        "report_max_area_km2": REPORT_SUMMARY_MAX_AREA_KM2 or None,
    }


@public.get(
    "/healthz", response_model=Health, tags=["health"], summary="Liveness check"
)
def healthz():
    """Answers as soon as the app is up, without touching the database.
    Needs no API key."""
    return {"ok": True}


@public.get(
    "/readyz",
    response_model=Ready,
    tags=["health"],
    summary="Readiness check",
    responses={503: {"model": Ready, "description": "A check failed"}},
)
def readyz(response: Response):
    """Checks that the API can reach Postgres and S3, which every data
    endpoint needs, and answers 503 if either fails. Results are reused for
    10 seconds. Needs no API key."""
    checks = readiness.status()
    ok = all(checks.values())
    response.status_code = 200 if ok else 503
    response.headers["Cache-Control"] = "no-store"
    return {"ok": ok, "checks": checks}


# Report jobs (rocktalk/api/reports.py), behind the same credentials.
api.include_router(make_router(current_release))


for _router in (api, public):
    app.include_router(_router, prefix=API_PREFIX)
    # The old paths, from before API_PREFIX, until clients have moved (#191).
    app.include_router(_router, include_in_schema=False)


def _redirect_to_prefix(request: Request) -> RedirectResponse:
    return RedirectResponse(API_PREFIX + request.url.path, status_code=308)


for _path in sorted(OLD_DOCS_PATHS):
    app.get(_path, include_in_schema=False)(_redirect_to_prefix)


# The MCP server (rocktalk/api/mcp_server.py): the API's data as tools for an
# MCP client, with the same credentials as the `api` router. It checks them
# itself, since it isn't a FastAPI route, which is also why the check below
# doesn't see it. After every router, so its tools can call any endpoint.
MCP_PATH = f"{API_PREFIX}/mcp"
mcp = mount_mcp(app, MCP_PATH, API_PREFIX, site_url=SITE_URL, issuer=AUTH_ISSUER)


if _open := unprotected_routes(app.routes, PUBLIC_PATHS):
    raise RuntimeError(
        f"routes without auth: {', '.join(_open)}. "
        "Put them on the `api` router, or add them to PUBLIC_PATHS."
    )
