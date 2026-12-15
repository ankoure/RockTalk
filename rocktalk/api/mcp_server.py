"""RockTalk as a Model Context Protocol server, at /api/mcp.

An MCP client (Claude, an IDE's assistant) connects here and gets RockTalk's
data as tools. The server is part of the API's process, not a service of its
own: :func:`mount` adds one route to the API's app, and ``main.py``'s lifespan
runs the session manager (``async with server.session_manager.run()``).

Transport: streamable HTTP, stateless, answering in JSON. No session outlives
its request and nothing is streamed, so a restart loses nothing and a request
is an ordinary POST to CloudFront and Caddy.

Auth: the same credentials as the API's data endpoints, a login token or an
API key (auth.py), checked before the MCP server sees the request. FastAPI's
dependencies don't reach a route like this one, and auth.unprotected_routes
doesn't look at it, so :class:`Authenticated` wraps it and
tests/test_api_mcp.py checks that a request without credentials is refused.

OAuth: an MCP client that has no credentials finds out how to get a token
from the 401. With ``site_url`` and ``issuer`` given, :func:`mount` serves
the protected resource metadata document (RFC 9728), which names this server
and the identity provider that issues its tokens, and every 401 points at it
(``WWW-Authenticate: Bearer resource_metadata=...``). The client then logs
the user in at the provider and comes back with a token, which is checked
like any other. The provider must let such clients in (client ID metadata
documents or dynamic client registration); that is its setting, not ours.

Tools don't read Postgres or S3. Each calls the API's own endpoint in this
process (httpx2's ASGI transport, no socket) with the caller's credentials, so
a tool answers what the endpoint answers: same validation, same data release,
same limits.

Kept free of env / DB setup so tests can import it directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx2
from fastapi import FastAPI, HTTPException
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .auth import API_KEY_HEADER, Principal, authenticate

INSTRUCTIONS = """\
RockTalk holds the geologic maps catalogued in the USGS National Geologic Map \
Database, published by the USGS and state geological surveys. Each map keeps \
its publisher's own unit names and descriptions. Answers come from a published \
release of the data. When you report what a map says, name the map it came from.\
"""

# The caller's credentials, passed on to the API endpoint a tool calls.
_CREDENTIAL_HEADERS = ("authorization", API_KEY_HEADER.lower())
_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def _bearer(authorization: str | None) -> str | None:
    """The token of an ``Authorization: Bearer <token>`` header, else None."""
    scheme, _, token = (authorization or "").partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


# Where RFC 9728 puts a resource's metadata: this, then the resource's path.
WELL_KNOWN = "/.well-known/oauth-protected-resource"


def _challenge(existing: str | None, metadata_url: str) -> str:
    """A 401's WWW-Authenticate with the metadata document's URL added."""
    pointer = f'resource_metadata="{metadata_url}"'
    if not existing or existing.strip().lower() == "bearer":
        return f"Bearer {pointer}"
    return f"{existing}, {pointer}"


class Authenticated:
    """ASGI wrapper: lets a request through to ``app`` only with a valid
    login token or API key, checked as auth.require_principal checks them,
    against ``state`` (the API app's). Otherwise answers as the API does:
    401, or 503 when tokens can't be checked. With ``metadata_url``, a 401
    says where the protected resource metadata is."""

    def __init__(self, app: ASGIApp, state: Any, metadata_url: str | None = None):
        self.app = app
        self.state = state
        self.metadata_url = metadata_url

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        try:
            # Off the event loop: a key or a new user is looked up in Postgres.
            principal: Principal = await run_in_threadpool(
                authenticate,
                self.state,
                _bearer(headers.get("authorization")),
                headers.get(API_KEY_HEADER),
            )
        except HTTPException as e:
            answer_headers = dict(e.headers or {})
            if e.status_code == 401 and self.metadata_url:
                answer_headers["WWW-Authenticate"] = _challenge(
                    answer_headers.get("WWW-Authenticate"), self.metadata_url
                )
            refusal = JSONResponse(
                {"detail": e.detail}, status_code=e.status_code, headers=answer_headers
            )
            await refusal(scope, receive, send)
            return
        scope.setdefault("state", {})["principal"] = principal
        await self.app(scope, receive, send)


class ApiCaller:
    """Calls the API's endpoints in this process, as the MCP request's caller."""

    def __init__(self, api: ASGIApp, prefix: str):
        self._transport = httpx2.ASGITransport(app=api)
        self._prefix = prefix

    async def get(
        self,
        ctx: Context,
        path: str,
        params: Mapping[str, Any] | None = None,
    ) -> Any:
        """The endpoint's JSON, or a ToolError with the API's own message
        (a 400's explains what to change)."""
        sent = ctx.headers or {}
        credentials = {h: sent[h] for h in _CREDENTIAL_HEADERS if sent.get(h)}
        async with httpx2.AsyncClient(
            transport=self._transport, base_url="http://rocktalk-api"
        ) as client:
            r = await client.get(
                self._prefix + path,
                params={k: v for k, v in (params or {}).items() if v is not None},
                headers=credentials,
            )
        if r.status_code != 200:
            try:
                detail = r.json()["detail"]
            except (ValueError, KeyError, TypeError):
                detail = r.text[:500]
            raise ToolError(f"RockTalk answered {r.status_code}: {detail}")
        return r.json()


def build_server(api: ApiCaller) -> MCPServer:
    """The MCP server and its tools."""
    server = MCPServer(
        "rocktalk",
        title="RockTalk",
        instructions=INSTRUCTIONS,
        website_url="https://rocktalk.andrewkoure.com",
        # MCPServer configures the root logger at this level. WARNING is what
        # an unconfigured root logger shows, so the API's logs stay as they
        # were, without a line from httpx2 for every call a tool makes.
        log_level="WARNING",
    )

    @server.tool(
        title="Current data release",
        annotations=_READ_ONLY,
        structured_output=True,
    )
    async def get_release(ctx: Context) -> dict[str, Any]:
        """Which release of RockTalk's data is being served, and how big it is.

        Returns the release's `id`, when its data was snapshotted
        (`snapshot_at`) and when it went live (`current_since`), how many
        maps (`datasets`), map units (`map_units`) and polygons (`features`)
        it has, and `report_max_area_km2`, the largest area in km² that one
        report can cover. Every other tool answers from this release. Use it
        to say how current or how large the data is; it takes no arguments."""
        release = await api.get(ctx, "/release")
        release.pop("tiles_url", None)  # where the web map's tiles are; no use here
        return release

    return server


def resource_metadata(resource: str, issuer: str) -> dict[str, Any]:
    """The protected resource metadata document (RFC 9728) for the MCP
    server at ``resource``, whose tokens ``issuer`` issues."""
    return {
        "resource": resource,
        "authorization_servers": [issuer],
        "bearer_methods_supported": ["header"],
        "resource_name": "RockTalk",
    }


def mount(
    app: FastAPI,
    path: str,
    api_prefix: str,
    site_url: str | None = None,
    issuer: str | None = None,
) -> MCPServer:
    """Serve the MCP server at ``path`` of ``app``, behind ``app``'s auth,
    with tools that call ``app``'s endpoints under ``api_prefix``.

    ``site_url`` is the origin people reach the app at and ``issuer`` the
    identity provider's issuer URL. With both, OAuth clients can discover how
    to log in (the module docstring); with either missing they can't, and
    the server takes only credentials the client was given some other way.

    The caller's lifespan must hold ``server.session_manager.run()`` open
    while the app serves; without it every MCP request fails."""
    server = build_server(ApiCaller(app, api_prefix))
    # Makes the session manager. The Starlette app it returns serves the one
    # path, so it can be the route's endpoint as it is.
    mcp_app = server.streamable_http_app(
        streamable_http_path=path,
        json_response=True,
        stateless_http=True,
        # Off: by default the SDK answers only requests whose Host is
        # localhost. That check protects a server on someone's own machine
        # from web pages they visit; here every request must carry a
        # credential that a browser doesn't add by itself.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    metadata_url = None
    if site_url and issuer:
        site_url = site_url.rstrip("/")
        document = resource_metadata(site_url + path, issuer)

        async def metadata(request: Request) -> JSONResponse:
            # Any origin may read it: a browser-based client fetches it
            # before it has anything to authenticate with.
            return JSONResponse(document, headers={"Access-Control-Allow-Origin": "*"})

        # Under the API's prefix, which is what the 401 points at: in
        # production only the prefix's paths reach this app (CloudFront sends
        # the rest of the site to the web app's bucket). Also at the RFC's own
        # path, for a client that looks there without reading the 401; that
        # one is reachable only where the whole site is this app, or once the
        # CDN routes it here.
        under_prefix = f"{api_prefix}{WELL_KNOWN}"
        metadata_url = site_url + under_prefix
        for metadata_path in (under_prefix, WELL_KNOWN + path):
            app.router.routes.append(Route(metadata_path, metadata, methods=["GET"]))
    # POST only. A GET would open the stream a server sends its own messages
    # on, and this one has none to send: the stream would stay open, silent,
    # until CloudFront cut it. A 405 is how a server says it offers no stream.
    app.router.routes.append(
        Route(
            path,
            endpoint=Authenticated(mcp_app, app.state, metadata_url),
            methods=["POST"],
        )
    )
    return server
