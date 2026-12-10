"""Auth for the RockTalk API: login tokens and API keys (#188).

A request proves who it is in one of two ways:

- ``Authorization: Bearer <token>``: an access token from the identity
  provider, Amazon Cognito (terraform/auth.tf; ``rocktalk/ops/login.py`` gets
  one). It is a JWT. :class:`TokenVerifier` checks its signature against the
  provider's published keys (its JWKS, cached), and checks its issuer,
  audience (our app client) and expiry. Nothing here is Cognito-specific
  beyond reading the app client from ``client_id`` when a token has no
  ``aud``, so another OIDC provider is a settings change. The first time a
  user's token arrives, :class:`Users` gives them an ``app_user`` row
  (migration 022).
- ``X-API-Key: <key>``: a key from the ``api_key`` table (migration 016),
  stored as a SHA-256 hash. ``rocktalk/ops/api_keys.py`` creates, lists and
  revokes keys, and prints a new key once, when it creates it. A key is 32
  random bytes, so a fast hash is enough to store it: unlike a password,
  there is nothing to guess. A key may belong to a user (``api_key.user_id``).

If a request sends both, only the token is checked.

Every data endpoint depends on :func:`require_principal`, which answers with
a :class:`Principal` or a 401. ``main.py`` refuses to start if a route outside
its public list lacks it (:func:`unprotected_routes`).

Kept free of env / DB setup so tests can import it directly.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import secrets
import threading
import time
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import jwt
from fastapi import HTTPException, Request, Security
from fastapi import routing as fastapi_routing
from fastapi.routing import APIRoute
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer


log = logging.getLogger(__name__)

API_KEY_HEADER = "X-API-Key"
KEY_PREFIX = "rt_"
# How much of a key api_key.key_prefix keeps in clear, to tell keys apart.
SHOWN_PREFIX_LEN = len(KEY_PREFIX) + 6
CACHE_TTL_S = 60.0

# What Cognito signs access tokens with (Auth0, Clerk and WorkOS too). A fixed
# list: taking the algorithm from the token would let one signed with HS256
# and our public key as the secret, or with "none", through.
ALGORITHMS = ["RS256"]
# The provider's keys are refetched this often, and sooner when a token names
# a key we haven't seen (the provider rotated its keys), but never more than
# once per JWKS_MIN_REFRESH_S, so a stream of made-up key ids can't turn into
# a stream of requests to the provider.
JWKS_TTL_S = 3600.0
JWKS_MIN_REFRESH_S = 60.0
# Clock skew allowed when checking exp, nbf and iat.
LEEWAY_S = 30
HTTP_TIMEOUT_S = 5.0

LOOKUP_SQL = """\
SELECT k.id::text AS api_key_id, k.name AS api_key_name, u.id::text AS user_id, u.email
  FROM api_key k
  LEFT JOIN app_user u ON u.id = k.user_id
 WHERE k.key_hash = :key_hash AND k.revoked_at IS NULL"""

USER_LOOKUP_SQL = """\
SELECT id::text AS user_id, email
  FROM app_user
 WHERE idp_issuer = :issuer AND idp_subject = :subject"""

# Two first requests can race; the loser's insert does nothing, and both then
# read the one row.
USER_CREATE_SQL = """\
INSERT INTO app_user (idp_issuer, idp_subject, email)
VALUES (:issuer, :subject, :email)
ON CONFLICT (idp_issuer, idp_subject) DO NOTHING"""

# What /readyz runs against Postgres (main._readiness_checks): the lookups
# every authenticated request starts with, with values that match no row. So
# it fails whenever those requests would: the login, the search_path, a
# grant, or a table the code needs that a migration hasn't made yet. (On
# 2026-11-22 the key lookup joined app_user before migration 022 was applied:
# every API key got a 500, while a check that read only api_key passed.)
READINESS_PROBES = (
    (LOOKUP_SQL, {"key_hash": ""}),
    (USER_LOOKUP_SQL, {"issuer": "", "subject": ""}),
)


@dataclass(frozen=True)
class Principal:
    """Who a request is from. A login token gives a user. An API key gives
    the key, and also its owner if it has one."""

    user_id: str | None = None  # app_user.id
    email: str | None = None
    api_key_id: str | None = None  # api_key.id
    api_key_name: str | None = None


# ------------------------------------------------------------------ API keys


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class ApiKeys:
    """Checks keys with ``lookup`` (key hash -> Principal, or None), caching
    each answer for ``ttl`` seconds so most requests skip the database. A
    revoked key keeps working until its cached answer expires."""

    def __init__(
        self,
        lookup: Callable[[str], Principal | None],
        ttl: float = CACHE_TTL_S,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._lookup = lookup
        self._ttl = ttl
        self._max_entries = max_entries
        self._clock = clock
        self._cache: dict[str, tuple[Principal | None, float]] = {}

    def principal_for(self, key: str) -> Principal | None:
        key_hash = hash_key(key)
        now = self._clock()
        hit = self._cache.get(key_hash)
        if hit is not None and hit[1] > now:
            return hit[0]
        principal = self._lookup(key_hash)
        if len(self._cache) >= self._max_entries:
            self._cache.clear()  # so a stream of bad keys can't grow it without bound
        self._cache[key_hash] = (principal, now + self._ttl)
        return principal


# -------------------------------------------------------------- login tokens


class TokenError(Exception):
    """A token was refused. The message says why, and goes in the 401."""


class TokenServiceUnavailable(Exception):
    """The provider's keys couldn't be fetched, so no token can be checked."""


def fetch_json(
    url: str,
    bearer: str | None = None,
    data: bytes | None = None,
    timeout: float = HTTP_TIMEOUT_S,
) -> Any:
    """GET (or, with ``data``, POST a form to) ``url`` and parse the JSON reply."""
    if not url.startswith("https://"):
        raise ValueError(f"refusing to fetch a non-HTTPS URL: {url}")
    headers = {"Accept": "application/json", "User-Agent": "rocktalk-api"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (HTTPS only, above)
        return json.load(r)


def discovery_url(issuer: str) -> str:
    return issuer.rstrip("/") + "/.well-known/openid-configuration"


def _audiences(claims: Mapping[str, Any]) -> set[str]:
    """Who the token is for: ``aud`` (a string or a list), or, when a token
    has none, ``client_id``. Cognito's access tokens name the app client only
    in ``client_id``."""
    aud = claims.get("aud", claims.get("client_id"))
    if isinstance(aud, str):
        return {aud}
    if isinstance(aud, list):
        return {a for a in aud if isinstance(a, str)}
    return set()


class TokenVerifier:
    """Checks the provider's access tokens.

    ``issuer`` is the provider's issuer URL, exactly as its tokens' ``iss``
    has it. Its OIDC discovery document gives the JWKS and userinfo URLs, and
    is fetched with the keys when the first token arrives, not at startup.
    ``audiences`` are the app client ids (or API identifiers) a token may be
    for. ``fetch`` and ``clock`` are for tests.

    Cognito marks its tokens with ``token_use``, so its ID tokens are refused
    even though their ``aud`` is our client. Providers that don't mark them
    put an API identifier in their access tokens' ``aud`` (Auth0's
    "audience"); make that the audience, not the client id, so their ID
    tokens don't pass."""

    def __init__(
        self,
        issuer: str,
        audiences: Iterable[str],
        fetch: Callable[..., Any] = fetch_json,
        clock: Callable[[], float] = time.monotonic,
        jwks_ttl: float = JWKS_TTL_S,
        min_refresh: float = JWKS_MIN_REFRESH_S,
        leeway: float = LEEWAY_S,
    ):
        if not issuer.startswith("https://"):
            raise ValueError(f"AUTH_ISSUER must be an https:// URL, not {issuer!r}")
        self.issuer = issuer
        self.audiences = frozenset(a for a in audiences if a)
        if not self.audiences:
            raise ValueError(
                "AUTH_AUDIENCE is empty: give the app client id(s) tokens are for"
            )
        self._fetch = fetch
        self._clock = clock
        self._ttl = jwks_ttl
        self._min_refresh = min_refresh
        self._leeway = leeway
        self._lock = threading.Lock()
        self._config: dict[str, Any] | None = None
        self._keys: dict[str, jwt.PyJWK] = {}
        self._expires = -math.inf  # when the keys are due to be refetched
        self._last_attempt = -math.inf  # when they last were, successfully or not

    def _discovery(self) -> dict[str, Any]:
        if self._config is None:
            doc = self._fetch(discovery_url(self.issuer))
            if not isinstance(doc, dict) or doc.get("issuer") != self.issuer:
                raise ValueError(f"discovery document's issuer isn't {self.issuer}")
            self._config = doc
        return self._config

    def _refresh(self) -> None:
        jwks = self._fetch(self._discovery()["jwks_uri"])
        keys = {}
        for k in jwks.get("keys", []) if isinstance(jwks, dict) else []:
            if (
                not isinstance(k, dict)
                or not k.get("kid")
                or k.get("use", "sig") != "sig"
            ):
                continue
            try:
                keys[k["kid"]] = jwt.PyJWK.from_dict(k)
            except jwt.PyJWTError:  # a key type or algorithm we don't use
                continue
        if not keys:
            raise ValueError("JWKS has no usable signing keys")
        self._keys = keys

    def _signing_key(self, kid: str) -> jwt.PyJWK:
        with self._lock:
            now = self._clock()
            due = now >= self._expires or kid not in self._keys
            if due and now - self._last_attempt >= self._min_refresh:
                self._last_attempt = now
                try:
                    self._refresh()
                    self._expires = now + self._ttl
                except (OSError, ValueError, KeyError, TypeError) as e:
                    # Keep the keys we have: an outage at the provider
                    # shouldn't log everyone out. Try again after min_refresh.
                    log.warning("couldn't fetch %s's signing keys: %s", self.issuer, e)
            key = self._keys.get(kid)
            have_keys = bool(self._keys)
        if key is None:
            if not have_keys:
                raise TokenServiceUnavailable(f"no signing keys from {self.issuer}")
            raise TokenError("invalid token: signed with an unknown key")
        return key

    def verify(self, token: str) -> dict[str, Any]:
        """The token's claims, or TokenError (TokenServiceUnavailable if the
        provider's keys can't be had)."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise TokenError("invalid token: not a JWT") from None
        if header.get("alg") not in ALGORITHMS:
            raise TokenError("invalid token: unexpected signing algorithm")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise TokenError("invalid token: no key id")
        key = self._signing_key(kid)
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=ALGORITHMS,
                issuer=self.issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iat", "iss", "sub"], "verify_aud": False},
            )
        except jwt.ExpiredSignatureError:
            raise TokenError("expired token: log in again") from None
        except jwt.InvalidTokenError as e:
            raise TokenError(f"invalid token: {e}") from None
        # Cognito's ID tokens are signed by the same keys and name our client
        # in `aud`; they're for the app, not for calling the API.
        if claims.get("token_use", "access") != "access":
            raise TokenError("invalid token: send the access token, not the ID token")
        if not _audiences(claims) & self.audiences:
            raise TokenError("invalid token: not issued for this API")
        return claims

    def userinfo(self, token: str) -> dict[str, Any]:
        """The provider's userinfo for a verified token ({} if it has no
        userinfo endpoint). Cognito's access tokens carry no email; this has it."""
        url = self._discovery().get("userinfo_endpoint")
        info = self._fetch(url, bearer=token) if url else {}
        return info if isinstance(info, dict) else {}


class Users:
    """The app_user behind a verified token, created on the user's first
    request. ``lookup(issuer, subject)`` returns the user's Principal or
    None; ``create(issuer, subject, email)`` inserts the row if it isn't there
    and returns the Principal. Found users are cached for ``ttl`` seconds."""

    def __init__(
        self,
        lookup: Callable[[str, str], Principal | None],
        create: Callable[[str, str, str | None], Principal],
        ttl: float = 300.0,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._lookup = lookup
        self._create = create
        self._ttl = ttl
        self._max_entries = max_entries
        self._clock = clock
        self._cache: dict[tuple[str, str], tuple[Principal, float]] = {}

    def principal_for(
        self, claims: Mapping[str, Any], userinfo: Callable[[], Mapping[str, Any]]
    ) -> Principal:
        ident = (claims["iss"], claims["sub"])
        now = self._clock()
        hit = self._cache.get(ident)
        if hit is not None and hit[1] > now:
            return hit[0]
        principal = self._lookup(*ident)
        if principal is None:
            principal = self._create(*ident, self._email(claims, userinfo))
        if len(self._cache) >= self._max_entries:
            self._cache.clear()
        self._cache[ident] = (principal, now + self._ttl)
        return principal

    @staticmethod
    def _email(
        claims: Mapping[str, Any], userinfo: Callable[[], Mapping[str, Any]]
    ) -> str | None:
        email = claims.get("email")
        if not email:
            try:
                email = userinfo().get("email")
            except (
                OSError,
                ValueError,
            ) as e:  # the account still gets made, without it
                log.warning("userinfo for %s failed: %s", claims.get("sub"), e)
        return email if isinstance(email, str) and email else None


# ------------------------------------------------------------ the dependency

bearer_scheme = HTTPBearer(
    auto_error=False,
    bearerFormat="JWT",
    description="An access token from RockTalk's login (Amazon Cognito). "
    "`rocktalk/ops/login.py` prints one.",
)
api_key_header = APIKeyHeader(
    name=API_KEY_HEADER,
    auto_error=False,
    description="A key from `rocktalk/ops/api_keys.py create`",
)

_CHALLENGE = {"WWW-Authenticate": "Bearer"}
_BAD_TOKEN = {"WWW-Authenticate": 'Bearer error="invalid_token"'}


def _token_principal(state, token: str) -> Principal:
    tokens: TokenVerifier | None = getattr(state, "tokens", None)
    if tokens is None:
        raise HTTPException(
            401,
            "this server doesn't accept login tokens yet: send an API key "
            f"in the {API_KEY_HEADER} header",
            headers=_CHALLENGE,
        )
    try:
        claims = tokens.verify(token)
    except TokenError as e:
        raise HTTPException(401, str(e), headers=_BAD_TOKEN) from None
    except TokenServiceUnavailable:
        raise HTTPException(
            503, "can't check login tokens right now; try again shortly"
        ) from None
    return state.users.principal_for(claims, lambda: tokens.userinfo(token))


def authenticate(state, token: str | None, key: str | None) -> Principal:
    """Who the credentials belong to, or an HTTPException (401, or 503 when
    tokens can't be checked). ``token`` is a bearer token and ``key`` an API
    key; with both, only the token is checked. ``state`` is the app's: its
    ``tokens`` (None: tokens are refused), ``users`` and ``api_keys``."""
    if token is not None:
        return _token_principal(state, token)
    if key:
        principal = state.api_keys.principal_for(key)
        if principal is None:
            raise HTTPException(401, "invalid or revoked API key")
        return principal
    raise HTTPException(
        401,
        "missing credentials: send a login token as "
        "`Authorization: Bearer <token>`, or an API key in the "
        f"{API_KEY_HEADER} header",
        headers=_CHALLENGE,
    )


def require_principal(
    request: Request,
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
    key: str | None = Security(api_key_header),
) -> Principal:
    """FastAPI dependency: who the request is from, or a 401. Checks tokens
    with the TokenVerifier in ``app.state.tokens`` (None: tokens are refused)
    and its users with ``app.state.users``; keys with the ApiKeys in
    ``app.state.api_keys``."""
    principal = authenticate(
        request.app.state, bearer.credentials if bearer is not None else None, key
    )
    request.state.principal = principal
    return principal


# ------------------------------------------------------- the startup check


def _api_routes(routes: Iterable) -> Iterator[tuple[str, Any]]:
    """(path, dependant) of every FastAPI route, as served: with the prefixes
    and dependencies of the routers it was included through.

    Since 0.16x, FastAPI keeps an included router as one wrapper entry in
    app.routes, and iter_route_contexts (what OpenAPI uses) flattens it.
    Older versions copied the router's routes into app.routes."""
    iter_contexts = getattr(fastapi_routing, "iter_route_contexts", None)
    if iter_contexts is None:
        for r in routes:
            if isinstance(r, APIRoute):
                yield r.path, r.dependant
        return
    for rc in iter_contexts(list(routes)):
        if isinstance(rc.original_route, APIRoute):
            yield rc.path, rc.dependant


def unprotected_routes(routes: Iterable, public_paths: Iterable[str]) -> list[str]:
    """Paths of API routes that don't depend on require_principal and aren't public.

    Only FastAPI routes count: the docs pages and static mounts serve no data."""
    public = set(public_paths)

    def protected(dependant) -> bool:
        return any(
            d.call is require_principal or protected(d) for d in dependant.dependencies
        )

    return sorted(
        path
        for path, dependant in _api_routes(routes)
        if path not in public and not protected(dependant)
    )
