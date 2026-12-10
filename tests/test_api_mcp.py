"""The MCP server at /api/mcp (rocktalk/api/mcp_server.py).

main.py can't be imported here (see test_api_auth.py), so these tests mount
the server on a small app the way main.py does: the key store in app.state,
the session manager run by the lifespan, and a stand-in for the endpoint the
tool calls. Requests are the JSON-RPC messages an MCP client posts.
"""

import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from api.auth import API_KEY_HEADER, ApiKeys, Principal, hash_key, new_key
from api.mcp_server import mount


GOOD = new_key()
LAPTOP = Principal(api_key_id=str(uuid.uuid4()), api_key_name="laptop")
ACCEPT = {"Accept": "application/json, text/event-stream"}
WITH_KEY = {**ACCEPT, API_KEY_HEADER: GOOD}

RELEASE = {
    "id": "r20261201",
    "snapshot_at": "2026-12-01T00:00:00Z",
    "current_since": "2026-12-02T00:00:00Z",
    "datasets": 3,
    "map_units": 40,
    "features": 5000,
    "tiles_url": "/tiles/r20261201/features.pmtiles",
    "report_max_area_km2": 1000.0,
}


class Api:
    """The small app, a client for it, and what its /release was sent."""

    def __init__(self, release_status: int = 200, **oauth):
        self.release_requests: list[dict[str, str]] = []

        @asynccontextmanager
        async def lifespan(app: FastAPI):
            async with app.state.mcp.session_manager.run():
                yield

        app = FastAPI(lifespan=lifespan)
        app.state.api_keys = ApiKeys({hash_key(GOOD): LAPTOP}.get)
        app.state.tokens = None  # as without AUTH_ISSUER: tokens are refused

        @app.get("/api/release", status_code=release_status)
        def release(request: Request):
            self.release_requests.append(dict(request.headers))
            if release_status != 200:
                return {"detail": "the data release to serve isn't available"}
            return RELEASE

        app.state.mcp = mount(app, "/api/mcp", "/api", **oauth)
        self.app = app

    def rpc(self, client, method, params=None, headers=WITH_KEY):
        body = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            body["params"] = params
        return client.post("/api/mcp", json=body, headers=headers)


@pytest.fixture
def api():
    return Api()


def call_tool(api, client, name, arguments=None, headers=WITH_KEY):
    r = api.rpc(
        client, "tools/call", {"name": name, "arguments": arguments or {}}, headers
    )
    assert r.status_code == 200, r.text
    return r.json()["result"]


# ----------------------------------------------------------------------- auth


def test_no_credentials_is_401(api):
    with TestClient(api.app) as client:
        for method in ("initialize", "tools/list", "tools/call"):
            r = api.rpc(client, method, headers=ACCEPT)
            assert r.status_code == 401
            assert r.headers["www-authenticate"] == "Bearer"
            assert "missing credentials" in r.json()["detail"]
    assert api.release_requests == []


def test_bad_key_is_401(api):
    with TestClient(api.app) as client:
        r = api.rpc(client, "tools/list", headers={**ACCEPT, API_KEY_HEADER: "rt_no"})
    assert r.status_code == 401
    assert r.json()["detail"] == "invalid or revoked API key"


def test_token_is_checked_not_waved_through(api):
    """With no token verifier configured, a bearer token is refused, as it is
    on the data endpoints, even beside a good key."""
    with TestClient(api.app) as client:
        r = api.rpc(
            client, "tools/list", headers={**WITH_KEY, "Authorization": "Bearer x.y.z"}
        )
    assert r.status_code == 401
    assert "doesn't accept login tokens" in r.json()["detail"]


def test_only_post(api):
    """No GET stream (it would hang open) and no session to DELETE."""
    with TestClient(api.app) as client:
        assert client.get("/api/mcp", headers=WITH_KEY).status_code == 405
        assert client.delete("/api/mcp", headers=WITH_KEY).status_code == 405


# ---------------------------------------------------------------------- OAuth

SITE = "https://rocktalk.example.org"
ISSUER = "https://clerk.rocktalk.example.org"
METADATA_URL = f"{SITE}/api/.well-known/oauth-protected-resource"


@pytest.fixture
def oauth_api():
    return Api(site_url=SITE + "/", issuer=ISSUER)


def test_401_points_at_the_metadata(oauth_api):
    with TestClient(oauth_api.app) as client:
        missing = oauth_api.rpc(client, "initialize", headers=ACCEPT)
        bad_key = oauth_api.rpc(
            client, "initialize", headers={**ACCEPT, API_KEY_HEADER: "rt_no"}
        )
    for r in (missing, bad_key):
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == (
            f'Bearer resource_metadata="{METADATA_URL}"'
        )


def test_metadata_names_the_server_and_the_issuer(oauth_api):
    with TestClient(oauth_api.app) as client:
        for path in (
            "/api/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/api/mcp",
        ):
            r = client.get(path)  # no credentials
            assert r.status_code == 200
            assert r.headers["access-control-allow-origin"] == "*"
            doc = r.json()
            assert doc["resource"] == f"{SITE}/api/mcp"
            assert doc["authorization_servers"] == [ISSUER]


def test_challenge_keeps_a_token_error():
    from api.mcp_server import _challenge

    assert _challenge('Bearer error="invalid_token"', METADATA_URL) == (
        f'Bearer error="invalid_token", resource_metadata="{METADATA_URL}"'
    )


def test_no_metadata_without_a_site_or_an_issuer(api):
    with TestClient(api.app) as client:
        assert (
            client.get("/api/.well-known/oauth-protected-resource").status_code == 404
        )
        r = api.rpc(client, "initialize", headers=ACCEPT)
    assert r.headers["www-authenticate"] == "Bearer"


# ------------------------------------------------------------------- protocol


def test_initialize(api):
    with TestClient(api.app) as client:
        r = api.rpc(
            client,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    result = r.json()["result"]
    assert result["serverInfo"]["name"] == "rocktalk"
    assert "National Geologic Map Database" in result["instructions"]
    assert "tools" in result["capabilities"]


def test_any_host_is_served(api):
    """The SDK's default answers only a localhost Host header; behind
    CloudFront the Host is the site's."""
    with TestClient(api.app, base_url="https://rocktalk.example.org") as client:
        assert api.rpc(client, "tools/list").status_code == 200


def test_tools_are_listed_read_only(api):
    with TestClient(api.app) as client:
        tools = api.rpc(client, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["get_release"]
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["description"]


# ---------------------------------------------------------------- get_release


def test_get_release(api):
    with TestClient(api.app) as client:
        result = call_tool(api, client, "get_release")
    assert result["isError"] is False
    expected = {k: v for k, v in RELEASE.items() if k != "tiles_url"}
    assert result["structuredContent"] == expected


def test_tool_calls_the_api_as_the_caller(api):
    with TestClient(api.app) as client:
        call_tool(api, client, "get_release")
    (sent,) = api.release_requests
    assert sent[API_KEY_HEADER.lower()] == GOOD
    assert "authorization" not in sent


def test_api_error_reaches_the_model():
    api = Api(release_status=503)
    with TestClient(api.app) as client:
        result = call_tool(api, client, "get_release")
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "503" in text and "isn't available" in text


def test_unknown_tool_is_an_error(api):
    with TestClient(api.app) as client:
        r = api.rpc(client, "tools/call", {"name": "drop_tables", "arguments": {}})
    body = r.json()
    assert "error" in body or body["result"]["isError"] is True
