"""A cache for S3 objects that every worktree shares, and a daily cap on S3 egress.

Every object a script on a workstation reads from the data bucket crosses the
internet, at $0.09/GB. Nothing used to cache: each run, worktree, retry and
dataset that shared an archive downloaded it again, and on 2026-11-18/19
726 GB came out of a 198 GB bucket. This module is the read path for them:

- ``download_file(s3, bucket, key, dest)`` replaces ``s3.download_file``. The
  object is fetched once into the cache ($ROCKTALK_S3_CACHE, default
  ~/.cache/rocktalk-s3), and ``dest`` becomes a hard link to it, or a copy
  where linking fails. Callers own ``dest``: they may delete it or write
  beside it. Cached files are read-only, so writing into one fails loudly
  instead of corrupting it for everyone.
- Raw downloads are named by their sha256 (``rocktalk/<page>/<sha256>/<name>``
  and the older ``ngmdb/...``), so a cached one needs no request at all.
  Other keys (``features/``, ``tiles/``) are rewritten in place, so each use
  asks S3 with a conditional GET on the cached ETag: an unchanged object
  costs a request, not its bytes.
- One lock file per key: concurrent workers and worktrees wait for the first
  download instead of repeating it.
- ``zip_members(s3, bucket, key, dest_dir, select)`` reads only the members
  it is asked for (the PDFs of a GIS zip, say) with Range requests, from the
  zip's central directory, instead of downloading the whole archive; members
  are cached too.
- Every byte pulled from S3 is charged to a ledger that all worktrees share
  (``ledger.sqlite`` in the cache folder) before it is read. Past
  ROCKTALK_S3_DAILY_GB in one UTC day, a download raises EgressCapExceeded
  instead. Cache hits cost nothing.

- The raw downloads can come through CloudFront instead (cdn.py), where the
  bytes are not S3 egress: free within CloudFront's 1 TB a month. With the
  ROCKTALK_CDN_* settings in place, a content-addressed key is read from the
  site's distribution with a signed URL, recorded in the ledger apart from
  the S3 egress and not counted against the daily cap. If CloudFront doesn't
  answer with the object, or the month's reads through it reach
  ROCKTALK_CDN_MONTHLY_GB, the read goes to S3 as before.

EgressCapExceeded derives from BaseException, not Exception, on purpose: the
scripts' ``except Exception`` handlers would otherwise record the cap as a
failed or skipped dataset and carry on with the next one.

Settings, read from the environment on every call:

  ROCKTALK_S3_CACHE        the cache folder, or "off" (default ~/.cache/rocktalk-s3)
  ROCKTALK_S3_CACHE_GB     its size cap; least recently used go first (default 40)
  ROCKTALK_S3_MIN_FREE_GB  also evict while the disk has less free (default 20)
  ROCKTALK_S3_DAILY_GB     egress cap per UTC day, all worktrees together (default 25)
  ROCKTALK_ALLOW_EGRESS    "1" lets a command go past the cap; the ledger records it
  ROCKTALK_CDN_URL, ROCKTALK_CDN_KEY_PAIR_ID, ROCKTALK_CDN_SIGNING_KEY
                           read raw downloads through CloudFront (cdn.py);
                           ops/pull_env.py writes them
  ROCKTALK_CDN_MONTHLY_GB  the most to read through CloudFront in one UTC month,
                           all worktrees together (default 500)
  ROCKTALK_IN_AWS          "1" where S3 reads are free (an instance in us-east-1):
                           no ledger and no cap; the cache still applies

Set ROCKTALK_ALLOW_EGRESS on the command line for one run, never in .env.

CLI:
    uv run python rocktalk/s3_cache.py stats [--days 7]
    uv run python rocktalk/s3_cache.py prune [--to-gb 30]
    uv run python rocktalk/s3_cache.py import-parquet-cache ~/.cache/rocktalk-parquet
    uv run python rocktalk/s3_cache.py sync features/ tiles/   # a local mirror for the API
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from botocore.exceptions import BotoCoreError, ClientError

import cdn
import connect
import remote_zip

log = logging.getLogger("s3_cache")

GB = 1_000_000_000
DEFAULT_ROOT = "~/.cache/rocktalk-s3"
DEFAULT_CACHE_GB = 40.0
DEFAULT_MIN_FREE_GB = 20.0
DEFAULT_DAILY_GB = 25.0
# Half of CloudFront's always-free 1 TB a month, which the site's visitors
# share (docs/deploy.md, "Costs").
DEFAULT_CDN_MONTHLY_GB = 500.0
CHUNK = 8 * 1024 * 1024
RESUMES = 3  # a broken stream is resumed with a Range request this often
# Keys that name their content (download_worker.py): <prefix>/<page id>/<sha256>/<name>.
# They never change, so a cached copy is always good.
IMMUTABLE_RE = re.compile(r"^(?:rocktalk|ngmdb)/[^/]+/(?P<sha>[0-9a-f]{64})/[^/]+$")
# Never evicted: about 7 GB, read by every tile build and coverage refresh,
# and revalidated with a 304.
PINNED_PREFIXES = ("features", "tiles")
STALE_PART_SECONDS = 24 * 3600


class EgressCapExceeded(BaseException):
    """A download would take today's S3 egress past ROCKTALK_S3_DAILY_GB."""


class CorruptDownload(Exception):
    """The bytes received don't match the object's length or the sha256 in its key."""


@dataclass(frozen=True)
class Fetched:
    path: Path  # dest when given, else the cached file
    size: int
    etag: str | None  # None for a cache hit on a content-addressed key
    hit: bool


# ------------------------------------------------------------------ settings


def _env_float(name: str, default: float) -> float:
    v = os.environ.get(name, "").strip()
    if not v:
        return default
    try:
        return float(v)
    except ValueError:
        raise ValueError(f"{name}={v!r} isn't a number") from None


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def cache_root() -> Path | None:
    """The cache folder, or None when ROCKTALK_S3_CACHE=off."""
    v = os.environ.get("ROCKTALK_S3_CACHE", "").strip()
    if v.lower() == "off":
        return None
    return Path(v or DEFAULT_ROOT).expanduser()


def state_root() -> Path:
    """Where the ledger lives: the cache folder, or the default one when caching is off."""
    return cache_root() or Path(DEFAULT_ROOT).expanduser()


def in_aws() -> bool:
    return _flag("ROCKTALK_IN_AWS")


def daily_cap_bytes() -> int:
    return int(_env_float("ROCKTALK_S3_DAILY_GB", DEFAULT_DAILY_GB) * GB)


def cdn_monthly_cap_bytes() -> int:
    return int(_env_float("ROCKTALK_CDN_MONTHLY_GB", DEFAULT_CDN_MONTHLY_GB) * GB)


def cache_cap_bytes() -> int:
    return int(_env_float("ROCKTALK_S3_CACHE_GB", DEFAULT_CACHE_GB) * GB)


def min_free_bytes() -> int:
    return int(_env_float("ROCKTALK_S3_MIN_FREE_GB", DEFAULT_MIN_FREE_GB) * GB)


# --------------------------------------------------------------------- paths


def is_immutable(key: str) -> bool:
    return IMMUTABLE_RE.match(key) is not None


def _kind(key: str) -> str:
    top = key.split("/", 1)[0]
    return {"features": "parquet", "tiles": "tiles"}.get(top, "object")


def _segment(s: str) -> str:
    """A key segment as a file name, escaping the ones a file system can't
    take (and a leading %, so escapes can't collide with real names)."""
    if s.startswith("%"):
        return "%" + s
    if s == "":
        return "%empty"
    if s in (".", ".."):
        return "%dot" * len(s)
    if len(s.encode()) > 200:
        return "%long-" + hashlib.sha256(s.encode()).hexdigest()
    return s


def object_path(root: Path, bucket: str, key: str) -> Path:
    """The cached copy of s3://bucket/key: ``objects/<bucket>/<key>``, a mirror
    of the bucket (FEATURES_BASE_URL can point the API at it)."""
    return root.joinpath(
        "objects", _segment(bucket), *(_segment(s) for s in key.split("/"))
    )


def _aux(root: Path, kind: str, bucket: str, key: str, suffix: str) -> Path:
    h = hashlib.sha256(f"{bucket}/{key}".encode()).hexdigest()
    return root / kind / h[:2] / f"{h}{suffix}"


@contextlib.contextmanager
def _locked(path: Path, waiting: str | None = None):
    """An exclusive flock on ``path``, held across processes and threads."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if waiting:
                log.info("%s", waiting)
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def _try_locked(path: Path):
    """Yields True with the lock held, or False at once if another holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def _read_meta(path: Path) -> dict | None:
    try:
        meta = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return None
    return meta if isinstance(meta, dict) and meta.get("etag") else None


def _write_meta(path: Path, meta: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(meta))
    os.replace(tmp, path)


# -------------------------------------------------------------------- ledger

_SCHEMA = """
CREATE TABLE IF NOT EXISTS egress (
    id       INTEGER PRIMARY KEY,
    day      TEXT NOT NULL,                -- UTC date
    ts       REAL NOT NULL,
    state    TEXT NOT NULL CHECK (state IN ('reserved', 'done', 'hit')),
    bytes    INTEGER NOT NULL,             -- transferred; for a hit, what it saved
    bucket   TEXT,
    key      TEXT,
    kind     TEXT,
    worktree TEXT,
    script   TEXT,
    pid      INTEGER,
    override INTEGER NOT NULL DEFAULT 0    -- went past the cap with ROCKTALK_ALLOW_EGRESS
);
CREATE INDEX IF NOT EXISTS egress_day ON egress (day, state);
-- Bytes read through CloudFront (cdn.py): not S3 egress, so not in the table
-- the daily cap sums.
CREATE TABLE IF NOT EXISTS cdn_read (
    id       INTEGER PRIMARY KEY,
    day      TEXT NOT NULL,                -- UTC date
    ts       REAL NOT NULL,
    bytes    INTEGER NOT NULL,
    bucket   TEXT,
    key      TEXT,
    kind     TEXT,
    worktree TEXT,
    script   TEXT,
    pid      INTEGER
);
CREATE INDEX IF NOT EXISTS cdn_read_day ON cdn_read (day);
"""
_warned_dotenv = False
_ledgers_ready: set[str] = set()


def _ledger() -> sqlite3.Connection:
    """A connection to the ledger, in autocommit mode. Each process sets the
    file up once (WAL mode, the table) under a file lock: processes creating
    it at the same moment can otherwise fail with "database is locked", which
    SQLite's busy timeout doesn't cover for a journal-mode change."""
    root = state_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / "ledger.sqlite"
    if str(path) not in _ledgers_ready or not path.exists():
        with _locked(root / "ledger.lock"):
            con = sqlite3.connect(path, timeout=60, isolation_level=None)
            try:
                con.execute("PRAGMA journal_mode=WAL")
                con.executescript(_SCHEMA)
            finally:
                con.close()
        _ledgers_ready.add(str(path))
    return sqlite3.connect(path, timeout=60, isolation_level=None)


def _today() -> str:
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


def _worktree() -> str:
    cwd = Path.cwd()
    for d in (cwd, *cwd.parents):
        if (d / ".git").exists():
            return str(d)
    return str(cwd)


def _script() -> str:
    return Path(sys.argv[0]).name if sys.argv and sys.argv[0] else "?"


def human(nbytes: float) -> str:
    """1.2 GB, 340 MB, 12 kB."""
    for unit, size in (("GB", GB), ("MB", 1e6), ("kB", 1e3)):
        if abs(nbytes) >= size:
            return f"{nbytes / size:.3g} {unit}"
    return f"{int(nbytes)} B"


def _cap_message(used: int, cap: int, need: int, bucket: str, key: str) -> str:
    return (
        f"S3 egress cap reached: this machine's scripts have pulled {human(used)} from S3 "
        f"today (UTC), and s3://{bucket}/{key} needs {human(need)} more, past the "
        f"{human(cap)} a day of ROCKTALK_S3_DAILY_GB. Reads from the bucket outside AWS "
        "are internet egress at $0.09/GB. Run corpus-wide passes on the us-east-1 batch "
        "runner, where S3 reads are free: `uv run python rocktalk/ops/batch_run.py submit -- "
        '<this command>` (docs/deploy.md, "Batch runner"). Or, if this read is worth it, '
        "run this one command again with ROCKTALK_ALLOW_EGRESS=1. `uv run python "
        "rocktalk/s3_cache.py stats` shows what used today's egress."
    )


def _warn_if_override_in_dotenv() -> None:
    global _warned_dotenv
    if _warned_dotenv:
        return
    _warned_dotenv = True
    try:
        from dotenv import dotenv_values, find_dotenv

        path = find_dotenv(usecwd=True)
        if path and "ROCKTALK_ALLOW_EGRESS" in dotenv_values(path):
            log.warning(
                "ROCKTALK_ALLOW_EGRESS is set in %s, which lifts the S3 egress cap for "
                "every run from this checkout. Set it on the command line for one run "
                "instead.",
                path,
            )
    except Exception:  # only a warning
        pass


def reserve(
    nbytes: int, *, bucket: str, key: str, kind: str | None = None
) -> int | None:
    """Charge ``nbytes`` to today's egress before they are read, or raise
    EgressCapExceeded. Returns the ledger row to settle(), or None where
    nothing is counted (ROCKTALK_IN_AWS). Race-free across processes: the
    check and the insert are one IMMEDIATE transaction."""
    if in_aws():
        return None
    cap, allow = daily_cap_bytes(), _flag("ROCKTALK_ALLOW_EGRESS")
    day = _today()
    con = _ledger()
    try:
        con.execute("BEGIN IMMEDIATE")
        used = con.execute(
            "SELECT COALESCE(SUM(bytes), 0) FROM egress WHERE day = ? AND state IN ('reserved', 'done')",
            (day,),
        ).fetchone()[0]
        over = used + nbytes > cap
        if over and not allow:
            con.execute("ROLLBACK")
            raise EgressCapExceeded(_cap_message(used, cap, nbytes, bucket, key))
        row = con.execute(
            "INSERT INTO egress (day, ts, state, bytes, bucket, key, kind, worktree, script, pid, override)"
            " VALUES (?, ?, 'reserved', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                day,
                time.time(),
                nbytes,
                bucket,
                key,
                kind or _kind(key),
                _worktree(),
                _script(),
                os.getpid(),
                int(over),
            ),
        ).lastrowid
        con.execute("COMMIT")
    finally:
        con.close()
    if over:
        log.warning(
            "ROCKTALK_ALLOW_EGRESS: past today's %s S3 egress cap (%s used) for s3://%s/%s",
            human(cap),
            human(used),
            bucket,
            key,
        )
        _warn_if_override_in_dotenv()
    return row


def settle(row: int | None, nbytes: int) -> None:
    """Record what a reservation actually transferred."""
    if row is None:
        return
    con = _ledger()
    try:
        con.execute(
            "UPDATE egress SET state = 'done', bytes = ? WHERE id = ?",
            (int(nbytes), row),
        )
    finally:
        con.close()


def charge(nbytes: int, *, bucket: str, key: str, kind: str | None = None) -> None:
    """reserve() and settle() at once, for a transfer whose size is known
    before it starts (a Range request)."""
    settle(reserve(nbytes, bucket=bucket, key=key, kind=kind), nbytes)


def _record_hit(nbytes: int, *, bucket: str, key: str) -> None:
    if in_aws():
        return
    con = _ledger()
    try:
        con.execute(
            "INSERT INTO egress (day, ts, state, bytes, bucket, key, kind, worktree, script, pid)"
            " VALUES (?, ?, 'hit', ?, ?, ?, ?, ?, ?, ?)",
            (
                _today(),
                time.time(),
                int(nbytes),
                bucket,
                key,
                _kind(key),
                _worktree(),
                _script(),
                os.getpid(),
            ),
        )
    finally:
        con.close()


def _record_cdn(nbytes: int, *, bucket: str, key: str, kind: str | None = None) -> None:
    """Record bytes read through CloudFront. Never charged to the S3 cap."""
    if nbytes <= 0:
        return
    con = _ledger()
    try:
        con.execute(
            "INSERT INTO cdn_read (day, ts, bytes, bucket, key, kind, worktree, script, pid)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _today(),
                time.time(),
                int(nbytes),
                bucket,
                key,
                kind or _kind(key),
                _worktree(),
                _script(),
                os.getpid(),
            ),
        )
    finally:
        con.close()


def cdn_used_this_month() -> int:
    """Bytes read through CloudFront so far this (UTC) month."""
    con = _ledger()
    try:
        return con.execute(
            "SELECT COALESCE(SUM(bytes), 0) FROM cdn_read WHERE day >= ?",
            (_today()[:8] + "01",),
        ).fetchone()[0]
    finally:
        con.close()


def used_today() -> int:
    """Bytes charged to today's (UTC) egress so far."""
    con = _ledger()
    try:
        return con.execute(
            "SELECT COALESCE(SUM(bytes), 0) FROM egress WHERE day = ? AND state IN ('reserved', 'done')",
            (_today(),),
        ).fetchone()[0]
    finally:
        con.close()


# -------------------------------------------------------------------- fetch


def _code(e: ClientError) -> str:
    return str(e.response.get("Error", {}).get("Code", ""))


def _status(e: ClientError) -> int:
    return int(e.response.get("ResponseMetadata", {}).get("HTTPStatusCode") or 0)


def _cdn_reader(bucket: str, key: str) -> cdn.CdnReader | None:
    """The CloudFront reader for this key, or None when it is read from S3:
    in AWS (S3 reads are free there, and closer), a key that isn't a raw
    download, another bucket than the distribution's, no ROCKTALK_CDN_*
    settings, or the month's reads through CloudFront at their cap."""
    if in_aws() or not is_immutable(key):
        return None
    if os.environ.get("BUCKET_NAME", "").strip() not in ("", bucket):
        return None
    reader = cdn.reader_from_env()
    if reader is None:
        return None
    cap = cdn_monthly_cap_bytes()
    if cdn_used_this_month() >= cap:
        cdn.warn_once(
            f"this month's reads through CloudFront reached {human(cap)} "
            "(ROCKTALK_CDN_MONTHLY_GB); reading from S3"
        )
        return None
    return reader


def _get(s3, bucket: str, key: str, **kw) -> dict | None:
    """get_object; None for 304 Not Modified (with IfNoneMatch). A raw
    download comes through CloudFront when it can (:func:`_cdn_reader`), its
    response marked ``Via: "cdn"``, and from S3 when CloudFront fails."""
    reader = _cdn_reader(bucket, key) if "IfNoneMatch" not in kw else None
    if reader is not None:
        try:
            return reader.get_object(Bucket=bucket, Key=key, **kw)
        except cdn.CdnError as e:
            log.warning("not read through CloudFront, reading from S3: %s", e)
    try:
        return s3.get_object(Bucket=bucket, Key=key, **kw)
    except ClientError as e:
        if "IfNoneMatch" in kw and (
            _status(e) == 304 or _code(e) in ("304", "NotModified")
        ):
            return None
        raise


def _stream(
    s3, bucket: str, key: str, resp: dict, part: Path
) -> tuple[int, str | None, str]:
    """Write a get_object response's body to ``part``, charged to the ledger
    first, resuming a broken stream with Range requests. Returns (size, etag,
    sha256 hex).

    Bytes that come through CloudFront are recorded, not charged. A stream
    that CloudFront breaks and S3 resumes is charged for what S3 sends."""
    size = int(resp["ContentLength"])
    etag = resp.get("ETag")
    row, charged_from = None, 0  # the S3 reservation, and where S3 took over
    if resp.get("Via") != "cdn":
        try:
            row = reserve(size, bucket=bucket, key=key)
        except EgressCapExceeded:
            resp["Body"].close()
            raise
    h, got, from_cdn = hashlib.sha256(), 0, 0
    try:
        with open(part, "wb") as f:
            body = resp["Body"]
            for attempt in range(RESUMES + 1):
                try:
                    for chunk in body.iter_chunks(CHUNK):
                        f.write(chunk)
                        h.update(chunk)
                        got += len(chunk)
                        if row is None:
                            from_cdn += len(chunk)
                    break
                except (BotoCoreError, ConnectionError, TimeoutError) as e:
                    if attempt == RESUMES or got >= size:
                        raise
                    log.warning(
                        "s3://%s/%s: stream broke at %d of %d bytes (%s); resuming",
                        bucket,
                        key,
                        got,
                        size,
                        e,
                    )
                    kw = {"Range": f"bytes={got}-"}
                    if etag:
                        kw["IfMatch"] = etag
                    again = _get(s3, bucket, key, **kw)
                    if row is None and again.get("Via") != "cdn":
                        try:
                            row = reserve(size - got, bucket=bucket, key=key)
                        except EgressCapExceeded:
                            again["Body"].close()
                            raise
                        charged_from = got
                    body = again["Body"]
    finally:
        settle(row, got - charged_from)
        _record_cdn(from_cdn, bucket=bucket, key=key)
    if got != size:
        raise CorruptDownload(f"s3://{bucket}/{key}: got {got} bytes, expected {size}")
    m = IMMUTABLE_RE.match(key)
    if m and h.hexdigest() != m["sha"]:
        raise CorruptDownload(
            f"s3://{bucket}/{key}: sha256 {h.hexdigest()} doesn't match its key"
        )
    return size, etag, h.hexdigest()


def _link(src: Path, dest: Path) -> None:
    """``dest`` as a hard link to ``src``, or a copy where links can't be made
    (another file system). FileNotFoundError if ``src`` is gone."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        dest.unlink()
    try:
        os.link(src, dest)
    except FileNotFoundError:
        raise
    except OSError as e:
        if e.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOTSUP):
            raise
        shutil.copyfile(src, dest)


def _download_direct(
    s3, bucket: str, key: str, dest: Path, resp: dict | None = None
) -> Fetched:
    """Not cached (ROCKTALK_S3_CACHE=off, or too big for the cache): straight
    into ``dest``, still charged to the ledger."""
    resp = resp or _get(s3, bucket, key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.part")
    try:
        size, etag, _ = _stream(s3, bucket, key, resp, part)
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return Fetched(dest, size, etag, hit=False)


def fetch(s3, bucket: str, key: str, dest: str | os.PathLike | None = None) -> Fetched:
    """s3://bucket/key through the cache; ``dest``, if given, becomes a hard
    link to (or copy of) the cached file. Raises EgressCapExceeded rather than
    download past today's cap."""
    root = cache_root()
    dest = Path(dest) if dest is not None else None
    if root is None:
        if dest is None:
            raise ValueError("fetch() needs dest when ROCKTALK_S3_CACHE=off")
        return _download_direct(s3, bucket, key, dest)

    obj = object_path(root, bucket, key)
    meta_path = _aux(root, "meta", bucket, key, ".json")
    immutable = is_immutable(key)
    stored = False
    for _ in range(3):  # again if the entry is evicted between finding and linking it
        with _locked(
            _aux(root, "locks", bucket, key, ".lock"),
            waiting=f"waiting for another process downloading s3://{bucket}/{key}",
        ):
            result, resp = None, None
            if obj.is_file():
                if immutable:
                    result = Fetched(obj, obj.stat().st_size, None, hit=True)
                elif meta := _read_meta(meta_path):
                    resp = _get(s3, bucket, key, IfNoneMatch=meta["etag"])
                    if resp is None:
                        result = Fetched(obj, int(meta["size"]), meta["etag"], hit=True)
            if result is not None:
                os.utime(obj)  # most recently used: evicted last
                _record_hit(result.size, bucket=bucket, key=key)
            else:
                resp = resp or _get(s3, bucket, key)
                if (
                    dest is not None
                    and int(resp["ContentLength"]) > cache_cap_bytes() // 4
                ):
                    log.info(
                        "s3://%s/%s is %.1f GB, too big to cache; downloading it directly",
                        bucket,
                        key,
                        int(resp["ContentLength"]) / GB,
                    )
                    return _download_direct(s3, bucket, key, dest, resp)
                result = _store(root, s3, bucket, key, resp, obj, meta_path, immutable)
                stored = True
            if dest is None:
                break
            try:
                _link(obj, dest)
            except FileNotFoundError:
                if obj.exists():
                    raise
                continue  # evicted under us: look again
            result = Fetched(dest, result.size, result.etag, result.hit)
            break
    else:
        raise RuntimeError(f"s3://{bucket}/{key} kept disappearing from the cache")
    if stored:
        maybe_evict(root)
    return result


def _store(
    root: Path,
    s3,
    bucket: str,
    key: str,
    resp: dict,
    obj: Path,
    meta_path: Path,
    immutable: bool,
) -> Fetched:
    tmp = root / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    part = tmp / f"{uuid.uuid4().hex}.part"
    try:
        size, etag, _ = _stream(s3, bucket, key, resp, part)
        os.chmod(part, 0o444)
        if not immutable:
            meta_path.unlink(missing_ok=True)  # no stale ETag beside new bytes
        obj.parent.mkdir(parents=True, exist_ok=True)
        os.replace(part, obj)
        if not immutable:
            _write_meta(
                meta_path, {"bucket": bucket, "key": key, "etag": etag, "size": size}
            )
    finally:
        part.unlink(missing_ok=True)
    log.info("downloaded s3://%s/%s (%s) into the cache", bucket, key, human(size))
    return Fetched(obj, size, etag, hit=False)


@contextlib.contextmanager
def exit_on_cap():
    """For a script's ``__main__``: end the run with the cap's message, not a
    traceback."""
    try:
        yield
    except EgressCapExceeded as e:
        raise SystemExit(str(e)) from None


def download_file(s3, bucket: str, key: str, dest: str | os.PathLike) -> Path:
    """Drop-in for ``s3.download_file(bucket, key, dest)``, through the cache."""
    return fetch(s3, bucket, key, dest).path


def put_file(
    bucket: str,
    key: str,
    src: str | os.PathLike,
    *,
    sha256: str | None = None,
    etag: str | None = None,
) -> bool:
    """Add a local file that was just uploaded as s3://bucket/key to the cache,
    so the next read of the key needn't download it: download_worker's file
    (content-addressed keys, checked against ``sha256``) or a freshly written
    parquet (with the ``etag`` put_object returned). The file is linked, or
    copied across file systems, and becomes read-only. Never raises: here the
    cache is only an optimisation."""
    if _put_file(bucket, key, src, sha256=sha256, etag=etag):
        root = cache_root()
        if root is not None:
            maybe_evict(root)
        return True
    return False


def _put_file(
    bucket: str,
    key: str,
    src: str | os.PathLike,
    *,
    sha256: str | None,
    etag: str | None,
) -> bool:
    try:
        root = cache_root()
        if root is None:
            return False
        m = IMMUTABLE_RE.match(key)
        if m:
            if sha256 != m["sha"]:
                return False
        elif not etag:
            return False
        src = Path(src)
        size = src.stat().st_size
        if size > cache_cap_bytes() // 4:
            return False
        obj = object_path(root, bucket, key)
        meta_path = _aux(root, "meta", bucket, key, ".json")
        with _locked(_aux(root, "locks", bucket, key, ".lock")):
            if m and obj.is_file():
                return True
            tmp = root / "tmp"
            tmp.mkdir(parents=True, exist_ok=True)
            part = tmp / f"{uuid.uuid4().hex}.part"
            try:
                _link(src, part)
                os.chmod(part, 0o444)
                if not m:
                    meta_path.unlink(missing_ok=True)
                obj.parent.mkdir(parents=True, exist_ok=True)
                os.replace(part, obj)
                if not m:
                    _write_meta(
                        meta_path,
                        {"bucket": bucket, "key": key, "etag": etag, "size": size},
                    )
            finally:
                part.unlink(missing_ok=True)
        return True
    except Exception as e:
        log.warning("not cached: s3://%s/%s: %s", bucket, key, e)
        return False


# -------------------------------------------------------------- zip members


@dataclass(frozen=True)
class ZipEntry:
    index: int  # position in the zip's central directory
    filename: str  # untrusted: never used as a path
    file_size: int
    compress_size: int


class S3RangeFile(remote_zip.RangeFile):
    """remote_zip.RangeFile over an S3 object: seekable, read in cached blocks
    with Range GETs, each charged to the egress ledger before it is sent, so
    zipfile can read one member without the rest of the archive."""

    def __init__(self, s3, bucket: str, key: str, *, size: int | None = None):
        self.s3, self.bucket, self.key = s3, bucket, key
        self.bytes_fetched = 0
        self._size_hint = size
        super().__init__(f"s3://{bucket}/{key}")

    def _probe(self, url: str) -> tuple[str, int]:
        if self._size_hint is not None:
            return url, self._size_hint
        self.requests += 1
        return url, int(
            self.s3.head_object(Bucket=self.bucket, Key=self.key)["ContentLength"]
        )

    def _fetch(self, start: int, end: int) -> bytes:
        self.requests += 1
        rng = f"bytes={start}-{end - 1}"
        data = self._fetch_cdn(rng)
        if data is None:
            charge(end - start, bucket=self.bucket, key=self.key, kind="range")
            data = self.s3.get_object(Bucket=self.bucket, Key=self.key, Range=rng)[
                "Body"
            ].read()
        self.bytes_fetched += len(data)
        return data

    def _fetch_cdn(self, rng: str) -> bytes | None:
        """The range through CloudFront, recorded and not charged; None when
        it has to come from S3."""
        reader = _cdn_reader(self.bucket, self.key)
        if reader is None:
            return None
        try:
            data = reader.get_object(Bucket=self.bucket, Key=self.key, Range=rng)[
                "Body"
            ].read()
        except (cdn.CdnError, ConnectionError) as e:
            log.warning("not read through CloudFront, reading from S3: %s", e)
            return None
        _record_cdn(len(data), bucket=self.bucket, key=self.key, kind="range")
        return data


def _suffix(filename: str) -> str:
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    return suffix if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix) else ""


def _entries(zf: zipfile.ZipFile) -> list[ZipEntry]:
    return [
        ZipEntry(i, info.filename, info.file_size, info.compress_size)
        for i, info in enumerate(zf.infolist())
    ]


def _member_dir(root: Path, bucket: str, key: str) -> Path:
    return root / "members" / hashlib.sha256(f"{bucket}/{key}".encode()).hexdigest()


def _zip_index(root: Path, s3, bucket: str, key: str) -> tuple[list[ZipEntry], int]:
    """The members of a remote zip and its size: cached as
    members/<h>/index.json, or read from its central directory with a few
    Range requests."""
    index = _member_dir(root, bucket, key) / "index.json"
    with _locked(_aux(root, "locks", bucket, key, ".lock")):
        try:
            data = json.loads(index.read_text())
            return [ZipEntry(**e) for e in data["entries"]], int(data["size"])
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            pass
        rf = S3RangeFile(s3, bucket, key)
        with zipfile.ZipFile(rf) as zf:
            entries = _entries(zf)
        _write_meta(
            index,
            {
                "bucket": bucket,
                "key": key,
                "size": rf.size,
                "entries": [e.__dict__ for e in entries],
            },
        )
        log.info(
            "read the member list of s3://%s/%s (%s, %d members) with %d requests",
            bucket,
            key,
            human(rf.size),
            len(entries),
            rf.requests,
        )
        return entries, rf.size


def zip_entries(s3, bucket: str, key: str) -> list[ZipEntry]:
    """The members of the zip at s3://bucket/key, without downloading it."""
    root = cache_root()
    obj = object_path(root, bucket, key) if root is not None else None
    if obj is not None and is_immutable(key) and obj.is_file():
        with zipfile.ZipFile(obj) as zf:
            return _entries(zf)
    if root is None or not is_immutable(key):
        with zipfile.ZipFile(S3RangeFile(s3, bucket, key)) as zf:
            return _entries(zf)
    return _zip_index(root, s3, bucket, key)[0]


def _member_name(e: ZipEntry) -> str:
    return f"member_{e.index}{_suffix(e.filename)}"


def zip_members(
    s3,
    bucket: str,
    key: str,
    dest_dir: str | os.PathLike,
    select: Callable[[ZipEntry], bool],
    name: Callable[[ZipEntry], str] | None = None,
) -> Iterator[tuple[ZipEntry, Path]]:
    """The members of the zip at s3://bucket/key that ``select`` accepts, as
    (entry, path) with each path in ``dest_dir`` under ``name(entry)`` (default
    ``member_<index><suffix>``; member names are untrusted and never used as
    paths). Lazy: a member is fetched when the iteration reaches it.

    Reads only those members, with Range requests, unless the whole zip is
    already cached; fetched members are cached under members/ and linked
    into ``dest_dir`` like download_file's objects."""
    dest_dir = Path(dest_dir)
    name = name or _member_name
    root = cache_root()
    if (
        root is not None
        and is_immutable(key)
        and object_path(root, bucket, key).is_file()
    ):
        yield from _members_from_local(
            object_path(root, bucket, key),
            dest_dir,
            select,
            name,
            bucket=bucket,
            key=key,
        )
        return
    if root is None or not is_immutable(key):
        # No member cache for these: read straight from S3, members only.
        rf = S3RangeFile(s3, bucket, key)
        with zipfile.ZipFile(rf) as zf:
            for e, info in zip(_entries(zf), zf.infolist()):
                if info.is_dir() or not select(e):
                    continue
                dest = dest_dir / name(e)
                dest.parent.mkdir(parents=True, exist_ok=True)
                _fit_readahead(rf, info)
                with zf.open(info) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out, CHUNK)
                yield e, dest
        return

    entries, size = _zip_index(root, s3, bucket, key)
    mdir = _member_dir(root, bucket, key)
    zf = None
    stored = False
    try:
        for e in entries:
            if e.filename.endswith("/") or not select(e):
                continue
            cached = mdir / _member_name(e)
            with _locked(
                _aux(root, "locks", bucket, f"{key}#member{e.index}", ".lock")
            ):
                if cached.is_file():
                    os.utime(cached)
                    _record_hit(
                        e.compress_size, bucket=bucket, key=f"{key}#{e.filename}"
                    )
                else:
                    if zf is None:
                        rf = S3RangeFile(s3, bucket, key, size=size)
                        zf = zipfile.ZipFile(rf)
                    info = zf.infolist()[e.index]
                    if info.filename != e.filename:
                        raise CorruptDownload(
                            f"s3://{bucket}/{key}: member {e.index} is "
                            f"{info.filename!r}, not {e.filename!r}"
                        )
                    tmp = root / "tmp"
                    tmp.mkdir(parents=True, exist_ok=True)
                    part = tmp / f"{uuid.uuid4().hex}.part"
                    _fit_readahead(rf, info)
                    try:
                        with zf.open(info) as src, open(part, "wb") as out:
                            shutil.copyfileobj(
                                src, out, CHUNK
                            )  # zipfile checks the CRC
                        os.chmod(part, 0o444)
                        cached.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(part, cached)
                    finally:
                        part.unlink(missing_ok=True)
                    stored = True
                dest = dest_dir / name(e)
                _link(cached, dest)
            yield e, dest
    finally:
        if zf is not None:
            zf.close()
        if stored:
            maybe_evict(root)


# Room for a member's local header: 30 bytes, its name, and an extra field
# that can differ from the central directory's copy.
_LOCAL_HEADER_SLACK = 64 * 1024


def _fit_readahead(rf: S3RangeFile, info: zipfile.ZipInfo) -> None:
    """Read ahead no further than the member about to be read. The default
    readahead (4 MiB) suits pamphlet PDFs; a 10 kB metadata file would pull
    the whole of it (#182)."""
    need = info.compress_size + 30 + len(info.filename.encode()) + _LOCAL_HEADER_SLACK
    rf.readahead = max(1, min(remote_zip.READAHEAD_BLOCKS, -(-need // rf.block)))


def _members_from_local(
    path: Path, dest_dir: Path, select, name, *, bucket: str, key: str
):
    os.utime(path)
    with zipfile.ZipFile(path) as zf:
        for e, info in zip(_entries(zf), zf.infolist()):
            if info.is_dir() or not select(e):
                continue
            dest = dest_dir / name(e)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
            _record_hit(e.compress_size, bucket=bucket, key=f"{key}#{e.filename}")
            yield e, dest


# --------------------------------------------------------------------- sync


def sync(s3, bucket: str, prefixes: list[str]) -> dict:
    """Mirror these prefixes into the cache: one listing, then a download of
    whatever isn't cached at its listed ETag. With features/ and tiles/
    mirrored, a local API reads them from disk (FEATURES_BASE_URL, TILES_PATH)."""
    root = cache_root()
    if root is None:
        raise SystemExit("ROCKTALK_S3_CACHE is off")
    counts = {"unchanged": 0, "fetched": 0, "bytes": 0}
    paginator = s3.get_paginator("list_objects_v2")
    for prefix in prefixes:
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for o in page.get("Contents", []):
                key = o["Key"]
                if key.endswith("/"):
                    continue
                obj = object_path(root, bucket, key)
                meta = _read_meta(_aux(root, "meta", bucket, key, ".json"))
                if obj.is_file() and (
                    is_immutable(key) or (meta and meta["etag"] == o["ETag"])
                ):
                    counts["unchanged"] += 1
                    continue
                f = fetch(s3, bucket, key)
                counts["fetched"] += 1
                counts["bytes"] += 0 if f.hit else f.size
    return counts


# ----------------------------------------------------------------- eviction


@dataclass
class CacheScan:
    total: int = 0  # bytes in objects/ and members/
    files: int = 0
    pinned: int = 0  # bytes under features/ and tiles/, never evicted
    shared: int = 0  # bytes also linked from elsewhere (an in-use temp dir)
    entries: list = field(
        default_factory=list
    )  # (mtime, size, path, pinned, nlink), oldest first


def scan(root: Path) -> CacheScan:
    s = CacheScan()
    for top in ("objects", "members"):
        base = root / top
        if not base.is_dir():
            continue
        for dirpath, _, names in os.walk(base):
            rel = Path(dirpath).relative_to(base).parts
            pinned = top == "objects" and len(rel) >= 2 and rel[1] in PINNED_PREFIXES
            for name in names:
                p = Path(dirpath, name)
                try:
                    st = p.stat()
                except FileNotFoundError:
                    continue
                s.total += st.st_size
                s.files += 1
                if pinned:
                    s.pinned += st.st_size
                if st.st_nlink > 1:
                    s.shared += st.st_size
                s.entries.append((st.st_mtime, st.st_size, p, pinned, st.st_nlink))
    s.entries.sort(key=lambda e: e[0])
    return s


def _clean_tmp(root: Path) -> None:
    """Partial downloads left by killed processes."""
    cutoff = time.time() - STALE_PART_SECONDS
    for p in (root / "tmp").glob("*.part"):
        with contextlib.suppress(FileNotFoundError):
            if p.stat().st_mtime < cutoff:
                p.unlink()


def evict(root: Path, target: int | None = None) -> dict:
    """Delete least recently used entries until the cache is at or under
    ``target`` bytes (default 90% of the cap) and the disk has
    ROCKTALK_S3_MIN_FREE_GB free. Skips features/ and tiles/, and files also
    linked from elsewhere (deleting them frees nothing). One evictor at a
    time; the others skip."""
    with _try_locked(root / "evict.lock") as got:
        if not got:
            return {"skipped": True}
        _clean_tmp(root)
        s = scan(root)
        goal = int(cache_cap_bytes() * 0.9) if target is None else target
        need_free = min_free_bytes()
        free = shutil.disk_usage(root).free
        freed = removed = 0
        total = s.total
        for _, size, path, pinned, nlink in s.entries:
            if total <= goal and free >= need_free:
                break
            if pinned or nlink > 1:
                continue
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            total -= size
            free += size
            freed += size
            removed += 1
        if removed:
            log.info(
                "evicted %d cached files (%.1f GB); the cache now holds %.1f GB",
                removed,
                freed / GB,
                total / GB,
            )
        return {
            "skipped": False,
            "removed": removed,
            "freed": freed,
            "total": total,
            "shared": s.shared,
            "pinned": s.pinned,
        }


def maybe_evict(root: Path) -> None:
    """evict() when over the size cap or under the free-space floor."""
    try:
        if (
            shutil.disk_usage(root).free < min_free_bytes()
            or scan_size(root) > cache_cap_bytes()
        ):
            evict(root)
    except Exception as e:  # the download itself succeeded
        log.warning("cache eviction failed: %s", e)


def scan_size(root: Path) -> int:
    total = 0
    for top in ("objects", "members"):
        for dirpath, _, names in os.walk(root / top):
            for name in names:
                with contextlib.suppress(FileNotFoundError):
                    total += os.stat(os.path.join(dirpath, name)).st_size
    return total


# ---------------------------------------------------------------- the CLI


def import_parquet_cache(src: Path, bucket: str) -> tuple[int, int]:
    """Adopt build_tiles.py's old --cache-dir (``<dataset id>.parquet`` with
    its ``.etag``) as features/dataset_id=<id>/part.parquet entries, by hard
    link: no download, no extra disk. Returns (imported, skipped)."""
    root = cache_root()
    if root is None:
        raise SystemExit("ROCKTALK_S3_CACHE is off")
    imported = skipped = 0
    for parquet in sorted(src.glob("*.parquet")):
        etag_file = parquet.with_suffix(".etag")
        if not etag_file.is_file():
            skipped += 1
            continue
        key = f"features/dataset_id={parquet.stem}/part.parquet"
        if _put_file(
            bucket, key, parquet, sha256=None, etag=etag_file.read_text().strip()
        ):
            imported += 1
        else:
            skipped += 1
    maybe_evict(root)
    return imported, skipped


def stats_report(days: int) -> str:
    root = state_root()
    con = _ledger()
    try:
        since = (
            dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=days - 1)
        ).isoformat()
        per_day = con.execute(
            """
            SELECT day,
                   SUM(CASE WHEN state IN ('reserved', 'done') THEN bytes ELSE 0 END),
                   SUM(CASE WHEN state = 'hit' THEN bytes ELSE 0 END),
                   SUM(state = 'hit'),
                   SUM(state IN ('reserved', 'done')),
                   SUM(override)
              FROM egress WHERE day >= ? GROUP BY day ORDER BY day""",
            (since,),
        ).fetchall()
        cdn_days = dict(
            con.execute(
                "SELECT day, SUM(bytes) FROM cdn_read WHERE day >= ? GROUP BY day",
                (since,),
            ).fetchall()
        )
        today = con.execute(
            """
            SELECT worktree, script, SUM(bytes), COUNT(*), SUM(override)
              FROM egress WHERE day = ? AND state IN ('reserved', 'done')
             GROUP BY worktree, script ORDER BY 3 DESC LIMIT 15""",
            (_today(),),
        ).fetchall()
    finally:
        con.close()
    cap = daily_cap_bytes()
    lines = [
        f"S3 egress charged by this machine's scripts (ledger {root / 'ledger.sqlite'}); "
        f"cap {cap / GB:g} GB per UTC day:"
    ]
    if not per_day and not cdn_days:
        lines.append("  nothing recorded yet")
    seen = {row[0] for row in per_day}
    per_day = sorted(
        per_day + [(day, 0, 0, 0, 0, 0) for day in cdn_days if day not in seen]
    )
    for day, pulled, saved, hits, misses, overrides in per_day:
        note = (
            f"  {overrides} past the cap with ROCKTALK_ALLOW_EGRESS"
            if overrides
            else ""
        )
        lines.append(
            f"  {day}  {pulled / GB:8.2f} GB pulled in {misses:5d} downloads   "
            f"{saved / GB:8.2f} GB served from the cache ({hits} hits)"
            + (
                f"   {cdn_days[day] / GB:8.2f} GB through CloudFront"
                if day in cdn_days
                else ""
            )
            + note
        )
    if cdn.reader_from_env() is not None or cdn_days:
        lines += [
            "",
            f"Through CloudFront this month (not S3 egress): "
            f"{cdn_used_this_month() / GB:.2f} GB of {cdn_monthly_cap_bytes() / GB:g} GB "
            "(ROCKTALK_CDN_MONTHLY_GB)",
        ]
    if today:
        lines += ["", "Today, by worktree and script:"]
        for worktree, script, nbytes, n, overrides in today:
            note = f"  ({overrides} over the cap)" if overrides else ""
            lines.append(f"  {nbytes / GB:8.2f} GB  {n:5d}  {script}  {worktree}{note}")
    cache = cache_root()
    lines.append("")
    if cache is None:
        lines.append("Cache: off (ROCKTALK_S3_CACHE=off)")
    else:
        s = scan(cache)
        free = shutil.disk_usage(cache).free if cache.exists() else 0
        lines.append(
            f"Cache {cache}: {s.total / GB:.1f} GB in {s.files} files (cap "
            f"{cache_cap_bytes() / GB:g} GB); features/ and tiles/ {s.pinned / GB:.1f} GB; "
            f"{s.shared / GB:.1f} GB also linked from elsewhere; disk free {free / GB:.0f} GB"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser(
        "stats", help="egress per day, today's by worktree, and the cache's size"
    )
    p.add_argument("--days", type=int, default=7)
    p = sub.add_parser("prune", help="evict least recently used entries")
    p.add_argument(
        "--to-gb", type=float, help="target size (default 90%% of ROCKTALK_S3_CACHE_GB)"
    )
    p = sub.add_parser(
        "sync",
        help="mirror prefixes (features/ tiles/) into the cache, "
        "downloading only what changed",
    )
    p.add_argument("prefix", nargs="+")
    p = sub.add_parser(
        "import-parquet-cache",
        help="adopt build_tiles.py's old --cache-dir by hard link, without downloading",
    )
    p.add_argument("dir", type=Path)
    args = ap.parse_args(argv)

    if args.cmd == "stats":
        print(stats_report(max(1, args.days)))
    elif args.cmd == "prune":
        root = cache_root()
        if root is None:
            raise SystemExit("ROCKTALK_S3_CACHE is off")
        r = evict(root, None if args.to_gb is None else int(args.to_gb * GB))
        if r.get("skipped"):
            print("another process is evicting; try again")
            return 1
        print(
            f"removed {r['removed']} files ({r['freed'] / GB:.2f} GB); the cache holds "
            f"{r['total'] / GB:.1f} GB, {r['pinned'] / GB:.1f} GB of it features/ and tiles/"
        )
        if r["shared"]:
            print(
                f"{r['shared'] / GB:.1f} GB is also linked from elsewhere (temp dirs of running or "
                "killed workers, e.g. /tmp/ingest_*), so it can't be freed until those go"
            )
    elif args.cmd == "sync":
        bucket = connect.bucket()
        s3 = connect.s3_client()
        with exit_on_cap():
            c = sync(s3, bucket, args.prefix)
        root = cache_root()
        print(
            f"{c['unchanged']} unchanged, {c['fetched']} fetched ({human(c['bytes'])}). "
            f"For a local API: FEATURES_BASE_URL={root / 'objects' / _segment(bucket)} "
            f"TILES_PATH={object_path(root, bucket, 'tiles/features.pmtiles')}"
        )
    elif args.cmd == "import-parquet-cache":
        bucket = connect.bucket()
        imported, skipped = import_parquet_cache(args.dir.expanduser(), bucket)
        print(
            f"imported {imported} parquets, skipped {skipped}. {args.dir} can be deleted now; "
            "the cache keeps its own links."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
