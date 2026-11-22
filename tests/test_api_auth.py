"""API-key auth (rocktalk/api/auth.py).

main.py can't be imported here (it needs a DB and S3 at import, and `rocktalk`
resolves to the Scrapy package on the test path), so these tests wire
require_api_key into a small app the same way main.py does: data routes on a
router that depends on it, the key store in app.state.api_keys.
"""

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request, Security
from fastapi.testclient import TestClient

from api.auth import (
    API_KEY_HEADER, KEY_PREFIX, SHOWN_PREFIX_LEN, ApiKeys, hash_key, new_key,
    require_api_key, unprotected_routes,
)


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeTable:
    """Stands in for the api_key table: hash -> name, counting lookups."""

    def __init__(self, keys: dict[str, str]):
        self.names = {hash_key(k): name for k, name in keys.items()}
        self.lookups = 0

    def __call__(self, key_hash):
        self.lookups += 1
        return self.names.get(key_hash)


GOOD = new_key()


# ------------------------------------------------------------ keys and hashes

def test_new_key_shape():
    k = new_key()
    assert k.startswith(KEY_PREFIX)
    assert len(k) == len(KEY_PREFIX) + 43     # 32 bytes, base64url without padding
    assert new_key() != k
    assert len(k[:SHOWN_PREFIX_LEN]) <= 16    # fits api_key.key_prefix


def test_hash_key_is_sha256_hex():
    assert hash_key("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


# -------------------------------------------------------------------- ApiKeys

def test_known_key_is_cached():
    table, clock = FakeTable({GOOD: "laptop"}), FakeClock()
    keys = ApiKeys(table, ttl=60, clock=clock)
    assert keys.name_for(GOOD) == "laptop"
    assert keys.name_for(GOOD) == "laptop"
    assert table.lookups == 1


def test_unknown_key_is_cached_too():
    table = FakeTable({})
    keys = ApiKeys(table, clock=FakeClock())
    assert keys.name_for("rt_nope") is None
    assert keys.name_for("rt_nope") is None
    assert table.lookups == 1


def test_revocation_takes_effect_after_ttl():
    table, clock = FakeTable({GOOD: "laptop"}), FakeClock()
    keys = ApiKeys(table, ttl=60, clock=clock)
    assert keys.name_for(GOOD) == "laptop"
    table.names.clear()                       # revoked
    clock.t += 59
    assert keys.name_for(GOOD) == "laptop"    # still cached
    clock.t += 2
    assert keys.name_for(GOOD) is None
    assert table.lookups == 2


def test_cache_is_bounded():
    table = FakeTable({})
    keys = ApiKeys(table, max_entries=3, clock=FakeClock())
    for i in range(10):
        keys.name_for(f"rt_bad{i}")
    assert len(keys._cache) <= 3


# ------------------------------------------------------- require_api_key, HTTP

def _app(keys: dict[str, str]) -> FastAPI:
    app = FastAPI()
    app.state.api_keys = ApiKeys(FakeTable(keys))
    api = APIRouter(dependencies=[Security(require_api_key)])

    @api.get("/data")
    def data(request: Request):
        return {"key_name": request.state.api_key_name}

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    app.include_router(api)
    return app


@pytest.fixture
def client():
    return TestClient(_app({GOOD: "laptop"}))


def test_missing_key_is_401(client):
    r = client.get("/data")
    assert r.status_code == 401
    assert API_KEY_HEADER in r.json()["detail"]


def test_wrong_key_is_401(client):
    r = client.get("/data", headers={API_KEY_HEADER: "rt_wrong"})
    assert r.status_code == 401
    assert r.json()["detail"] == "invalid or revoked API key"


def test_good_key_passes_and_names_itself(client):
    r = client.get("/data", headers={API_KEY_HEADER: GOOD})
    assert r.status_code == 200
    assert r.json() == {"key_name": "laptop"}


def test_key_in_query_string_is_not_accepted(client):
    # Keys in URLs end up in access logs and browser history.
    assert client.get("/data", params={"api_key": GOOD}).status_code == 401


def test_public_route_needs_no_key(client):
    assert client.get("/healthz").status_code == 200


def test_openapi_offers_the_key_header(client):
    spec = client.get("/openapi.json").json()
    scheme = spec["components"]["securitySchemes"]["APIKeyHeader"]
    assert scheme == {"type": "apiKey", "in": "header", "name": API_KEY_HEADER,
                      "description": scheme["description"]}
    assert spec["paths"]["/data"]["get"]["security"] == [{"APIKeyHeader": []}]
    assert "security" not in spec["paths"]["/healthz"]["get"]


# --------------------------------------------------------- unprotected_routes

def test_unprotected_routes_finds_open_data_routes():
    app = _app({})

    @app.get("/leak")
    def leak():
        return {}

    @app.get("/also-guarded", dependencies=[Security(require_api_key)])
    def also_guarded():
        return {}

    def needs_key(name: str = Depends(require_api_key)):
        return name

    @app.get("/nested")
    def nested(_: str = Depends(needs_key)):
        return {}

    assert unprotected_routes(app.routes, {"/healthz"}) == ["/leak"]
    assert unprotected_routes(app.routes, {"/healthz", "/leak"}) == []


def test_unprotected_routes_looks_inside_included_routers():
    # FastAPI 0.16x keeps an included router as one wrapper entry in
    # app.routes; a check of top-level routes alone would see none of these.
    app = FastAPI()
    guarded = APIRouter(dependencies=[Security(require_api_key)])
    inner = APIRouter()
    exposed = APIRouter(prefix="/v2")

    @guarded.get("/data")
    def data():
        return {}

    @inner.get("/deep")
    def deep():
        return {}

    @exposed.get("/leak")
    def leak():
        return {}

    guarded.include_router(inner, prefix="/in")   # inherits guarded's dependency
    app.include_router(guarded)
    app.include_router(exposed)

    assert unprotected_routes(app.routes, set()) == ["/v2/leak"]


def test_unprotected_routes_ignores_docs_pages():
    app = _app({})
    paths = {getattr(r, "path", None) for r in app.routes}
    assert {"/openapi.json", "/docs"} <= paths
    assert unprotected_routes(app.routes, {"/healthz"}) == []


def test_unprotected_routes_checks_every_copy_of_a_router_included_twice():
    # main.py includes its routers under /api and again at their old paths
    # (#191); a leak shows up at both, and the hidden copy is checked too.
    app = FastAPI()
    guarded = APIRouter(dependencies=[Security(require_api_key)])
    open_ = APIRouter()

    @guarded.get("/data")
    def data():
        return {}

    @open_.get("/leak")
    def leak():
        return {}

    for router in (guarded, open_):
        app.include_router(router, prefix="/api")
        app.include_router(router, include_in_schema=False)

    assert unprotected_routes(app.routes, set()) == ["/api/leak", "/leak"]
    assert unprotected_routes(app.routes, {"/api/leak"}) == ["/leak"]
