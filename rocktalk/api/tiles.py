"""Byte ranges of the map's PMTiles archive (#101).

``build_tiles.py`` writes every ingested polygon into one PMTiles archive,
``features.pmtiles``, kept in the bucket next to the parquets. MapLibre reads
it with the ``pmtiles`` protocol: one HTTP range request for the header and
root directory, then one per leaf directory and tile. There is no tile server.

In production the API never sees these requests: CloudFront serves
``/tiles/*`` from the bucket and caches it (terraform/cdn.tf, #183). The
API's ``GET /tiles/features.pmtiles`` is for development. It answers each
range from a local archive when ``TILES_PATH`` is set (``FileTiles``), and
otherwise from the bucket (``S3Tiles``). Like CloudFront, it wants no API key
(#181).

Kept free of env / S3 setup so tests can import it directly.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

# Larger than any directory or tile, smaller than the archive: a request for
# the whole multi-gigabyte file is a client bug, not a tile.
MAX_RANGE_BYTES = 32 * 1024 * 1024

# Browsers keep a range 5 minutes; CloudFront keeps the archive a day, or
# until build_tiles.py --upload invalidates it. build_tiles.py uploads the
# archive with this header, and the API's own answers carry it too.
CACHE_CONTROL = "public, max-age=300, s-maxage=86400"

_RANGE = re.compile(r"bytes=(\d+)-(\d+)")
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")


class TilesNotFound(Exception):
    """The archive hasn't been built (or uploaded) yet, or can't be read."""


class RangeNotSatisfiable(Exception):
    """The range starts past the end of the archive."""

    def __init__(self, size: int | None):
        super().__init__(f"range not satisfiable (archive is {size} bytes)")
        self.size = size


def parse_range(header: str | None) -> tuple[int, int]:
    """``Range: bytes=start-end`` -> (start, end), inclusive. Only the one
    closed range the pmtiles client sends is accepted. Raises ValueError."""
    m = _RANGE.fullmatch((header or "").strip())
    if not m:
        raise ValueError("send a single closed byte range: Range: bytes=start-end")
    start, end = int(m.group(1)), int(m.group(2))
    if end < start:
        raise ValueError("range end is before its start")
    if end - start + 1 > MAX_RANGE_BYTES:
        raise ValueError(f"ranges are limited to {MAX_RANGE_BYTES} bytes")
    return start, end


@dataclass(frozen=True)
class Chunk:
    data: bytes
    start: int
    end: int       # inclusive; less than asked for at the end of the archive
    size: int      # the whole archive
    etag: str | None


def response_headers(c: Chunk) -> dict[str, str]:
    """Headers for a 206 answer. The pmtiles client compares ETags across
    requests and starts over when the archive changes, so a rebuild that
    replaces it mid-session is picked up rather than mixed with the old one."""
    h = {
        "Content-Range": f"bytes {c.start}-{c.end}/{c.size}",
        "Accept-Ranges": "bytes",
        "Cache-Control": CACHE_CONTROL,
    }
    if c.etag:
        h["ETag"] = c.etag
    return h


class S3Tiles:
    """The archive as an S3 object, read one range per call."""

    def __init__(self, client, bucket: str, key: str):
        self.client, self.bucket, self.key = client, bucket, key

    def read(self, start: int, end: int) -> Chunk:
        from botocore.exceptions import ClientError

        try:
            r = self.client.get_object(Bucket=self.bucket, Key=self.key, Range=f"bytes={start}-{end}")
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            # Without s3:ListBucket (the instance role has none), S3 answers
            # a missing key with AccessDenied, as it does a key outside the
            # role's prefixes.
            if code in ("NoSuchKey", "404", "AccessDenied", "403"):
                raise TilesNotFound(self.key) from None
            if code == "InvalidRange":
                raise RangeNotSatisfiable(self._size()) from None
            raise
        data = r["Body"].read()
        m = _CONTENT_RANGE.fullmatch(r.get("ContentRange") or "")
        if m:
            first, last, size = (int(g) for g in m.groups())
        else:  # S3 answers 200 with the whole object if it is empty
            first, last, size = 0, len(data) - 1, len(data)
        return Chunk(data, first, last, size, r.get("ETag"))

    def _size(self) -> int | None:
        try:
            return self.client.head_object(Bucket=self.bucket, Key=self.key)["ContentLength"]
        except Exception:
            return None


class FileTiles:
    """A local archive (``TILES_PATH``), for development."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def read(self, start: int, end: int) -> Chunk:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            raise TilesNotFound(str(self.path)) from None
        if start >= st.st_size:
            raise RangeNotSatisfiable(st.st_size)
        end = min(end, st.st_size - 1)
        with open(self.path, "rb") as f:
            f.seek(start)
            data = f.read(end - start + 1)
        etag = f'"{st.st_size:x}-{st.st_mtime_ns:x}"'
        return Chunk(data, start, start + len(data) - 1, st.st_size, etag)


def tiles_from_env(s3_client_factory, bucket: str | None):
    """``FileTiles`` if TILES_PATH is set, else ``S3Tiles`` on TILES_KEY
    (default ``tiles/features.pmtiles``) in the bucket."""
    path = os.getenv("TILES_PATH")
    if path:
        return FileTiles(path)
    return S3Tiles(s3_client_factory(), bucket, os.getenv("TILES_KEY") or "tiles/features.pmtiles")
