"""List and extract members of a remote zip with HTTP Range reads (#5).

Some archives are too big to download whole just to look for a sidecar
(USGS DR-1210 ``full-db_V2.zip`` is 10.7 GB, UMN C-55 ``c55_dvd.zip`` 1.8 GB,
UGS ``Provo30x60_OFR-586DM.zip`` 1.26 GB, mostly a GeoTIFF). A zip's
central directory sits at the end of the file, so the member list costs one
or two Range requests, and any single member can then be fetched by its
offset without touching the rest.

:class:`RangeFile` is a seekable, read-only file object over HTTP Range;
``zipfile.ZipFile`` works on it unchanged (zip64 included).

CLI:
    uv run python rocktalk/remote_zip.py URL                      # list members
    uv run python rocktalk/remote_zip.py URL --sidecars --out DIR # fetch sidecars
    uv run python rocktalk/remote_zip.py URL --member a/b.csv --out DIR
"""

from __future__ import annotations

import argparse
import io
import logging
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import requests


log = logging.getLogger("remote_zip")

BLOCK = 256 * 1024
MAX_CACHED_BLOCKS = 64  # 16 MiB of read cache
READAHEAD_BLOCKS = 16  # 4 MiB per request when reading a member
TIMEOUT = (15, 120)
# Sidecar members bigger than this are not fetched by --sidecars.
MAX_SIDECAR_BYTES = 50 * 1024 * 1024


class RangeNotSupported(Exception):
    """The server ignores Range requests (answers 200 with the whole body)."""


def _session() -> requests.Session:
    try:
        from rocktalk.resolvers.http import session

        return session()
    except Exception:  # standalone use without the Scrapy settings on the path
        return requests.Session()


class RangeFile(io.RawIOBase):
    """Seekable read-only view of a remote file, fetched in cached blocks."""

    def __init__(
        self, url: str, sess: requests.Session | None = None, block: int = BLOCK
    ):
        self._session = sess
        self.block = block
        # Blocks fetched at once on a cache miss; s3_cache.zip_members lowers it
        # to fit a small member.
        self.readahead = READAHEAD_BLOCKS
        self.requests = 0
        self._pos = 0
        self._cache: dict[int, bytes] = {}
        self.url, self.size = self._probe(url)

    @property
    def session(self) -> requests.Session:
        """Made on first use, so a subclass that reads elsewhere (s3_cache's
        S3RangeFile) never builds the crawler's session."""
        if self._session is None:
            self._session = _session()
        return self._session

    def _probe(self, url: str) -> tuple[str, int]:
        self.requests += 1
        with self.session.get(
            url,
            headers={"Range": "bytes=0-0"},
            stream=True,
            timeout=TIMEOUT,
            allow_redirects=True,
        ) as r:
            r.raise_for_status()
            if r.status_code != 206:
                raise RangeNotSupported(
                    f"{url}: HTTP {r.status_code} to a Range request"
                )
            m = re.search(r"/(\d+)\s*$", r.headers.get("Content-Range", ""))
            if not m:
                raise RangeNotSupported(f"{url}: no total size in Content-Range")
            # Later requests go straight to the final URL, skipping redirects.
            return r.url, int(m.group(1))

    # io.RawIOBase -----------------------------------------------------------

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self.size}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def _fetch(self, start: int, end: int) -> bytes:
        """Bytes [start, end) in one request."""
        self.requests += 1
        r = self.session.get(
            self.url, headers={"Range": f"bytes={start}-{end - 1}"}, timeout=TIMEOUT
        )
        r.raise_for_status()
        if r.status_code != 206:
            raise RangeNotSupported(
                f"{self.url}: HTTP {r.status_code} to a Range request"
            )
        return r.content

    def _blocks(self, first: int, last: int) -> None:
        """Make blocks first..last cached, fetching each missing run at once."""
        i = first
        while i <= last:
            if i in self._cache:
                i += 1
                continue
            j = i
            while j + 1 <= last and j + 1 not in self._cache:
                j += 1
            data = self._fetch(i * self.block, min((j + 1) * self.block, self.size))
            for k in range(i, j + 1):
                off = (k - i) * self.block
                self._cache[k] = data[off : off + self.block]
            i = j + 1
        while len(self._cache) > max(MAX_CACHED_BLOCKS, last - first + 1):
            self._cache.pop(next(iter(self._cache)))

    def readinto(self, b) -> int:
        n = min(len(b), self.size - self._pos)
        if n <= 0:
            return 0
        start, end = self._pos, self._pos + n
        if n > MAX_CACHED_BLOCKS * self.block:
            data = self._fetch(start, end)  # big member body: stream past the cache
        else:
            first, last = start // self.block, (end - 1) // self.block
            fetch_to = last
            if any(k not in self._cache for k in range(first, last + 1)):
                # Sequential member reads: fetch ahead instead of one request
                # per block.
                fetch_to = min(
                    max(last, first + self.readahead - 1), (self.size - 1) // self.block
                )
            self._blocks(first, fetch_to)
            data = b"".join(self._cache[k] for k in range(first, last + 1))
            data = data[start - first * self.block : end - first * self.block]
        b[: len(data)] = data
        self._pos += len(data)
        return len(data)

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = self.size - self._pos
        buf = bytearray(max(0, min(size, self.size - self._pos)))
        n = self.readinto(buf)
        return bytes(buf[:n])


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------

_EXT_KIND = {
    ".csv": "csv",
    ".mdb": "mdb",
    ".accdb": "mdb",
    ".xls": "xls",
    ".xlsx": "xlsx",
    ".ods": "ods",
    ".txt": "txt",
    ".met": "txt",
    ".xml": "xml",
    ".pdf": "pdf",
    ".e00": "e00",
    ".shp": "shp",
    ".zip": "archive",
    ".tar": "archive",
    ".gz": "archive",
    ".tgz": "archive",
    ".z": "archive",
    ".7z": "archive",
    ".tif": "raster",
    ".tiff": "raster",
    ".img": "raster",
    ".jp2": "raster",
    ".ecw": "raster",
    ".sid": "raster",
    ".asc": "raster",
    ".dem": "raster",
}
# Kinds that can hold unit descriptions (sidecars.py reads all but pdf/mdb;
# pamphlet PDFs go to extract_pdf_dmu.py).
SIDECAR_KINDS = {
    "csv",
    "dbf_without_shp",
    "xls",
    "xlsx",
    "ods",
    "txt",
    "xml",
    "pdf",
    "mdb",
}


@dataclass
class RemoteMember:
    path: str
    size: int
    compressed_size: int
    kind: str


def kind_from_name(name: str, all_names: set[str]) -> str:
    """Kind from the member name alone (content can't be sniffed remotely).

    Like sidecars.sniff_kind, except FGDC XML/text can't be told from other
    XML/text without reading it, and coverage directories show up as files.
    """
    p = PurePosixPath(name)
    ext = p.suffix.lower()
    if ext == ".dbf":
        stem = str(p.with_suffix("")).lower()
        return "shp" if f"{stem}.shp" in all_names else "dbf_without_shp"
    if ext == ".gdbtable" or any(
        part.lower().endswith(".gdb") for part in p.parts[:-1]
    ):
        return "gdb"
    if ext == ".adf":
        return "coverage"
    return _EXT_KIND.get(ext, "other")


def list_members(url: str, sess: requests.Session | None = None) -> list[RemoteMember]:
    """Every file in the remote zip, from its central directory."""
    rf = RangeFile(url, sess)
    with zipfile.ZipFile(rf) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
    lowered = {i.filename.lower() for i in infos}
    out = [
        RemoteMember(
            i.filename,
            i.file_size,
            i.compress_size,
            kind_from_name(i.filename, lowered),
        )
        for i in infos
    ]
    log.info(
        "listed %d members of %s (%d bytes) in %d requests",
        len(out),
        url,
        rf.size,
        rf.requests,
    )
    return out


def _safe_target(out: Path, name: str) -> Path | None:
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if (
        not parts
        or name.startswith(("/", "\\"))
        or ".." in parts
        or re.match(r"^[A-Za-z]:", parts[0])
    ):
        return None
    target = (out / Path(*parts)).resolve()
    return target if out.resolve() in target.parents else None


def extract_members(
    url: str, names, out: Path, sess: requests.Session | None = None
) -> list[Path]:
    """Fetch only ``names`` from the remote zip into ``out``.

    Contents are untrusted data: written, never executed; names that would
    escape ``out`` are skipped.
    """
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    wanted = set(names)
    written = []
    rf = RangeFile(url, sess)
    with zipfile.ZipFile(rf) as zf:
        for info in zf.infolist():
            if info.filename not in wanted or info.is_dir():
                continue
            target = _safe_target(out, info.filename)
            if target is None:
                log.warning("skipping unsafe member %r", info.filename)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, length=BLOCK)
            written.append(target)
    log.info(
        "extracted %d members from %s in %d requests", len(written), url, rf.requests
    )
    return written


def _group(path: str) -> str:
    """The unit a member is kept or left out with: the file geodatabase it
    is in ('c51_dvd/spatial/SandModel.gdb'), else its folder."""
    parts = PurePosixPath(path).parts
    for i, part in enumerate(parts[:-1]):
        if part.lower().endswith(".gdb"):
            return "/".join(parts[: i + 1])
    return "/".join(parts[:-1])


def without_bulk(
    members: list[RemoteMember], max_group_bytes: int
) -> tuple[list[RemoteMember], dict[str, int]]:
    """``members`` without the geodatabases and folders that hold more than
    ``max_group_bytes`` (uncompressed) between their own files, and what was
    left out as ``{group: bytes}``.

    The bulk of an atlas DVD zip is rasters: UMN C-51's 8.4 GB is 15 GB of
    sand-model grids in one .gdb beside 0.1-0.3 GB vector geodatabases. A
    geodatabase is kept or left out whole, since part of one can't be opened.
    """
    totals: dict[str, int] = {}
    for m in members:
        totals[_group(m.path)] = totals.get(_group(m.path), 0) + m.size
    left_out = {g: n for g, n in totals.items() if n > max_group_bytes}
    return [m for m in members if _group(m.path) not in left_out], left_out


def repack_members(src, names, dest: Path) -> int:
    """Write a zip at ``dest`` holding only ``names`` of the zip ``src`` (a
    path or a seekable file, e.g. a :class:`RangeFile`), under the same member
    names. Returns how many were written."""
    wanted = set(names)
    n = 0
    with (
        zipfile.ZipFile(src) as zin,
        zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zout,
    ):
        for info in zin.infolist():
            if info.filename not in wanted or info.is_dir():
                continue
            with (
                zin.open(info) as r,
                zout.open(info.filename, "w", force_zip64=True) as w,
            ):
                shutil.copyfileobj(r, w, length=BLOCK)
            n += 1
    return n


def sidecar_members(
    members: list[RemoteMember], max_bytes: int = MAX_SIDECAR_BYTES
) -> list[RemoteMember]:
    """Members worth fetching for a sidecar check: small non-spatial files."""
    return [m for m in members if m.kind in SIDECAR_KINDS and m.size <= max_bytes]


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("url")
    ap.add_argument(
        "--sidecars",
        action="store_true",
        help="fetch every small table / text / metadata / PDF member",
    )
    ap.add_argument(
        "--member", action="append", default=[], help="member path to fetch"
    )
    ap.add_argument("--out", type=Path, help="directory to write fetched members to")
    args = ap.parse_args()

    members = list_members(args.url)
    if not (args.sidecars or args.member):
        for m in members:
            print(f"{m.size:>14,}  {m.kind:<16} {m.path}")
        return
    if not args.out:
        raise SystemExit("--out is required to fetch members")
    names = set(args.member) | (
        {m.path for m in sidecar_members(members)} if args.sidecars else set()
    )
    for p in extract_members(args.url, names, args.out):
        print(p)


if __name__ == "__main__":
    main()
