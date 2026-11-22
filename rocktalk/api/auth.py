"""API-key auth for the bbox report API.

Clients send a key in the X-API-Key header. Keys live in the ``api_key``
table (migration 016) as SHA-256 hashes; ``rocktalk/api_keys.py`` creates,
lists and revokes them, and prints a new key once, when it creates it.
A key is 32 random bytes, so a fast hash is enough to store it: unlike a
password, there is nothing to guess.

A request's :class:`Principal` (``request.state.principal``) says which key
sent it; its key owns the report jobs it submits (rocktalk/api/reports.py).

Every data endpoint depends on :func:`require_api_key`. ``main.py`` refuses
to start if a route outside its public list lacks it
(:func:`unprotected_routes`).

Kept free of env / DB setup so tests can import it directly.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, Security
from fastapi import routing as fastapi_routing
from fastapi.routing import APIRoute
from fastapi.security import APIKeyHeader


API_KEY_HEADER = "X-API-Key"
KEY_PREFIX = "rt_"
# How much of a key api_key.key_prefix keeps in clear, to tell keys apart.
SHOWN_PREFIX_LEN = len(KEY_PREFIX) + 6
CACHE_TTL_S = 60.0

LOOKUP_SQL = ("SELECT id::text AS api_key_id, name AS api_key_name FROM api_key "
              "WHERE key_hash = :key_hash AND revoked_at IS NULL")


@dataclass(frozen=True)
class Principal:
    """Who a request is from: an active API key. (#188 adds users.)"""

    api_key_id: str | None = None     # api_key.id
    api_key_name: str | None = None


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class ApiKeys:
    """Checks keys with ``lookup`` (key hash -> Principal, or None), caching
    each answer for ``ttl`` seconds so most requests skip the database. A
    revoked key keeps working until its cached answer expires."""

    def __init__(self, lookup: Callable[[str], Principal | None], ttl: float = CACHE_TTL_S,
                 max_entries: int = 10_000, clock: Callable[[], float] = time.monotonic):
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

    def name_for(self, key: str) -> str | None:
        principal = self.principal_for(key)
        return principal.api_key_name if principal else None


api_key_header = APIKeyHeader(name=API_KEY_HEADER, auto_error=False,
                              description="A key from `rocktalk/api_keys.py create`")


def require_api_key(request: Request, key: str | None = Security(api_key_header)) -> str:
    """FastAPI dependency: the key's name, or a 401. Checks the key with the
    :class:`ApiKeys` in ``app.state.api_keys``, and leaves the key's
    :class:`Principal` in ``request.state.principal`` and its name in
    ``request.state.api_key_name``."""
    if not key:
        raise HTTPException(401, f"missing API key: send it in the {API_KEY_HEADER} header")
    principal = request.app.state.api_keys.principal_for(key)
    if principal is None:
        raise HTTPException(401, "invalid or revoked API key")
    request.state.principal = principal
    request.state.api_key_name = principal.api_key_name
    return principal.api_key_name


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
    """Paths of API routes that don't depend on require_api_key and aren't public.

    Only FastAPI routes count: the docs pages and static mounts serve no data."""
    public = set(public_paths)

    def protected(dependant) -> bool:
        return any(d.call is require_api_key or protected(d) for d in dependant.dependencies)

    return sorted(path for path, dependant in _api_routes(routes)
                  if path not in public and not protected(dependant))
