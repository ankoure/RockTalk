"""The data bucket's raw downloads through CloudFront, with signed URLs.

A workstation that reads the bucket pays internet egress, $0.09/GB
(rocktalk/s3_cache.py). The same bytes through the site's CloudFront
distribution cost nothing within CloudFront's always-free 1 TB a month, and
S3 doesn't charge for what it sends CloudFront. So the distribution also
serves the raw downloads (``/rocktalk/*`` and ``/ngmdb/*``, the
content-addressed keys download_worker.py writes), to requests whose URL is
signed with the key in ``terraform/archives_cdn.tf``. Nothing else can read
them: an unsigned request gets 403.

:class:`CdnReader` reads a key the way s3_cache.py reads it from S3:
``get_object(Bucket, Key, Range=, IfMatch=)`` returns ``Body``,
``ContentLength`` and ``ETag``, and ``Via: "cdn"`` so the ledger knows the
bytes weren't S3 egress. Anything but the object's bytes raises
:class:`CdnError`, and s3_cache.py reads the key from S3 instead.

Settings (``rocktalk/ops/pull_env.py`` writes them to the workstation .env):

  ROCKTALK_CDN_URL          the site, e.g. https://rocktalk.gtfscast.com
  ROCKTALK_CDN_KEY_PAIR_ID  the CloudFront public key's ID
  ROCKTALK_CDN_SIGNING_KEY  its RSA private key, as base64 of the PEM

With none of them set, every read goes to S3, as before.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import logging
import os
import time
from collections.abc import Callable, Mapping
from urllib.parse import quote

import requests
from botocore.signers import CloudFrontSigner
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

log = logging.getLogger("cdn")

SETTINGS = ("ROCKTALK_CDN_URL", "ROCKTALK_CDN_KEY_PAIR_ID", "ROCKTALK_CDN_SIGNING_KEY")
# CloudFront checks the expiry when a request starts; a download under way
# runs on. Each request signs its own URL, so this only has to outlast the
# wait for a first byte.
URL_TTL_S = 3600
TIMEOUT = (10, 120)  # connect, read


class CdnError(Exception):
    """CloudFront didn't answer with the object's bytes."""


class _Body:
    """A streamed response, as botocore's StreamingBody is read here."""

    def __init__(self, resp: requests.Response):
        self._resp = resp

    def iter_chunks(self, chunk_size: int = 1024 * 1024):
        try:
            yield from self._resp.iter_content(chunk_size)
        except requests.RequestException as e:
            # What s3_cache._stream resumes from with a Range request.
            raise ConnectionError(str(e)) from e

    def read(self) -> bytes:
        return b"".join(self.iter_chunks())

    def close(self) -> None:
        self._resp.close()


class CdnReader:
    def __init__(
        self,
        base_url: str,
        key_pair_id: str,
        private_key_pem: bytes,
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.time,
    ):
        key = serialization.load_pem_private_key(private_key_pem, password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("the CDN signing key must be an RSA private key")
        self.base_url = base_url.rstrip("/")
        self._signer = CloudFrontSigner(
            key_pair_id, lambda msg: key.sign(msg, padding.PKCS1v15(), hashes.SHA1())
        )
        self._session = session or requests.Session()
        self._clock = clock

    def url(self, key: str) -> str:
        """A signed URL for the key, good for URL_TTL_S. The path is the key,
        percent-encoded: S3 reads a bare + in a path as a space."""
        expires = dt.datetime.fromtimestamp(
            int(self._clock()) + URL_TTL_S, dt.timezone.utc
        )
        return self._signer.generate_presigned_url(
            f"{self.base_url}/{quote(key, safe='/')}", date_less_than=expires
        )

    def _request(self, method: str, key: str, headers: dict) -> requests.Response:
        try:
            resp = self._session.request(
                method,
                self.url(key),
                # The bytes as stored: no transfer compression to undo.
                headers={"Accept-Encoding": "identity", **headers},
                stream=True,
                timeout=TIMEOUT,
            )
        except requests.RequestException as e:
            raise CdnError(f"{self.base_url}/{key}: {e}") from e
        if resp.status_code not in (200, 206) or "Content-Length" not in resp.headers:
            status, reason = resp.status_code, resp.reason
            resp.close()
            raise CdnError(f"{self.base_url}/{key}: HTTP {status} {reason}")
        return resp

    def get_object(
        self,
        Bucket: str,
        Key: str,
        Range: str | None = None,
        IfMatch: str | None = None,
    ) -> dict:
        headers = {}
        if Range:
            headers["Range"] = Range
        if IfMatch:
            headers["If-Match"] = IfMatch
        resp = self._request("GET", Key, headers)
        if Range and resp.status_code != 206:
            resp.close()
            raise CdnError(f"{self.base_url}/{Key}: no partial content for {Range}")
        return {
            "Body": _Body(resp),
            "ContentLength": int(resp.headers["Content-Length"]),
            "ETag": resp.headers.get("ETag"),
            "Via": "cdn",
        }


_warned: set[str] = set()


def warn_once(message: str) -> None:
    if message not in _warned:
        _warned.add(message)
        log.warning("%s", message)


_readers: dict[tuple[str, str, str], CdnReader | None] = {}


def reader_from_env(env: Mapping[str, str] = os.environ) -> CdnReader | None:
    """The reader the settings describe, or None when none of them is set.
    Settings that are incomplete or unusable are warned about once and give
    None too: the read then goes to S3, under its egress cap."""
    url, key_pair_id, key_b64 = (env.get(name, "").strip() for name in SETTINGS)
    if not (url or key_pair_id or key_b64):
        return None
    config = (url, key_pair_id, key_b64)
    if config not in _readers:
        reader = None
        if not all(config):
            warn_once(
                f"reading from S3, not CloudFront: set all of {', '.join(SETTINGS)} "
                "(uv run python rocktalk/ops/pull_env.py)"
            )
        else:
            try:
                reader = CdnReader(
                    url, key_pair_id, base64.b64decode(key_b64, validate=True)
                )
            except (binascii.Error, ValueError) as e:
                warn_once(
                    "reading from S3, not CloudFront: ROCKTALK_CDN_SIGNING_KEY is "
                    f"not base64 of an RSA private key in PEM ({e})"
                )
        _readers[config] = reader
    return _readers[config]
