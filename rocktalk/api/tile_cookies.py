"""Signed cookies for the map tiles, when they need a login (#184).

Behind CloudFront (#183) the map reads ``/tiles/*`` from the bucket, not
through the API. To keep the tiles for signed-in users, the ``/tiles/*``
behavior trusts a key group (``terraform/tile_signing.tf``) and answers 403
to any request without valid signed cookies. ``POST /session/tiles`` sets them
for a caller the API has authenticated:

- ``CloudFront-Policy``: a custom policy that allows ``TILES_COOKIE_RESOURCE``
  (``https://<domain>/tiles/*``) until an expiry, base64-encoded;
- ``CloudFront-Signature``: the policy's RSA-SHA1 signature, made with the
  private key of the key group's public key;
- ``CloudFront-Key-Pair-Id``: the ID of that CloudFront public key.

They are set for path ``/tiles/`` on the API's own domain, so the browser
sends them with every range request pmtiles makes. That needs no CORS, and
no tile traffic goes through the API. A cookie can't be revoked, only left to
expire, so the cookies last hours (``TILES_COOKIE_TTL_S``, 12 by default),
and the map refreshes them.

Signing is off unless ``TILES_KEY_PAIR_ID`` is set. Then the tiles are
public, or the API serves them itself (``rocktalk/api/tiles.py``), and the
endpoint answers 204, with no cookies.

Kept free of env setup (except :func:`signer_from_env`) so tests can import
it directly.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

# Cookie paths match by prefix. A "/tiles/*" path, as in AWS's examples,
# would only match paths that begin with a literal asterisk.
COOKIE_PATH = "/tiles/"
DEFAULT_TTL_S = 12 * 3600
SETTINGS = "TILES_KEY_PAIR_ID, TILES_SIGNING_KEY and TILES_COOKIE_RESOURCE"


def cloudfront_b64(data: bytes) -> str:
    """Base64, with the three characters CloudFront replaces: + = / become - _ ~."""
    return base64.b64encode(data).decode().translate(str.maketrans("+=/", "-_~"))


def custom_policy(resource: str, expires: int) -> str:
    """The policy as compact JSON. CloudFront checks the signature over these
    exact bytes. The layout is the same as botocore's CloudFrontSigner."""
    statement = {
        "Resource": resource,
        "Condition": {"DateLessThan": {"AWS:EpochTime": expires}},
    }
    return json.dumps({"Statement": [statement]}, separators=(",", ":"))


@dataclass(frozen=True)
class TileCookies:
    values: dict[str, str]  # cookie name -> value
    expires: int  # Unix time
    max_age: int  # seconds
    resource: str


class TileCookieSigner:
    """Signs cookies for ``resource`` (a CloudFront policy resource, where
    ``*`` matches anything) that last ``ttl_s`` seconds."""

    def __init__(
        self,
        key_pair_id: str,
        private_key_pem: bytes,
        resource: str,
        ttl_s: int = DEFAULT_TTL_S,
        clock: Callable[[], float] = time.time,
    ):
        key = serialization.load_pem_private_key(private_key_pem, password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("the tile signing key must be an RSA private key")
        if ttl_s <= 0:
            raise ValueError("the tile cookies' lifetime must be positive")
        self._key = key
        self._clock = clock
        self.key_pair_id = key_pair_id
        self.resource = resource
        self.ttl_s = ttl_s

    def sign(self) -> TileCookies:
        expires = int(self._clock()) + self.ttl_s
        policy = custom_policy(self.resource, expires).encode()
        signature = self._key.sign(policy, padding.PKCS1v15(), hashes.SHA1())
        return TileCookies(
            values={
                "CloudFront-Policy": cloudfront_b64(policy),
                "CloudFront-Signature": cloudfront_b64(signature),
                "CloudFront-Key-Pair-Id": self.key_pair_id,
            },
            expires=expires,
            max_age=self.ttl_s,
            resource=self.resource,
        )


def set_cookies(response, cookies: TileCookies) -> None:
    """Adds a Set-Cookie header to a Starlette ``response`` for each cookie.

    The cookies are host-only (no Domain), Secure and HttpOnly, and SameSite
    is Strict: only the map's own range requests need them."""
    for name, value in cookies.values.items():
        response.set_cookie(
            name,
            value,
            max_age=cookies.max_age,
            path=COOKIE_PATH,
            secure=True,
            httponly=True,
            samesite="strict",
        )


def signer_from_env(env: Mapping[str, str] = os.environ) -> TileCookieSigner | None:
    """A signer from the environment, or None if none of its settings is set.

    - ``TILES_KEY_PAIR_ID``: the CloudFront public key's ID.
    - ``TILES_SIGNING_KEY``: its RSA private key, as base64 of the PEM, so that
      it fits on one line of .env.
    - ``TILES_COOKIE_RESOURCE``: what the cookies open, e.g.
      ``https://rocktalk.gtfscast.com/tiles/*``.
    - ``TILES_COOKIE_TTL_S``: the cookies' lifetime, 12 hours by default.

    If only some are set, it raises RuntimeError: a half-configured
    deployment should fail at startup, not serve a map without tiles."""
    key_pair_id = env.get("TILES_KEY_PAIR_ID") or ""
    key_b64 = env.get("TILES_SIGNING_KEY") or ""
    resource = env.get("TILES_COOKIE_RESOURCE") or ""
    if not (key_pair_id or key_b64 or resource):
        return None
    if not (key_pair_id and key_b64 and resource):
        raise RuntimeError(
            f"signed tile cookies need all of {SETTINGS} "
            "(docs/deploy.md, Tiles behind a login)"
        )
    try:
        pem = base64.b64decode(key_b64, validate=True)
    except binascii.Error:
        raise RuntimeError(
            "TILES_SIGNING_KEY must be the base64 of a PEM private key"
        ) from None
    try:
        ttl_s = int(env.get("TILES_COOKIE_TTL_S") or DEFAULT_TTL_S)
        return TileCookieSigner(key_pair_id, pem, resource, ttl_s)
    except ValueError as e:
        raise RuntimeError(f"bad tile cookie settings: {e}") from None
