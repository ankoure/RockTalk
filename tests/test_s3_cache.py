"""rocktalk/s3_cache.py: the shared S3 cache and the daily egress cap, against a
fake S3 client. tests/conftest.py gives every test its own cache folder."""

import errno
import hashlib
import multiprocessing
import os
import pickle
import time
from pathlib import Path

import pytest
from botocore.exceptions import ClientError, ResponseStreamingError

import remote_zip
import s3_cache
from s3_cache import CorruptDownload, EgressCapExceeded

BUCKET = "bucket"


def raw_key(data: bytes, name: str = "map.zip") -> str:
    """A content-addressed key, as download_worker names them."""
    return f"rocktalk/page-1/{hashlib.sha256(data).hexdigest()}/{name}"


PARQUET_KEY = "features/dataset_id=abc/part.parquet"


class Body:
    def __init__(self, data: bytes, break_at: int | None = None):
        self.data, self.break_at, self.read_bytes, self.closed = (
            data,
            break_at,
            0,
            False,
        )

    def iter_chunks(self, size):
        for i in range(
            0, len(self.data), 3
        ):  # small chunks, so a break lands mid-stream
            if self.break_at is not None and self.read_bytes >= self.break_at:
                raise ResponseStreamingError(error="connection reset")
            chunk = self.data[i : i + 3]
            self.read_bytes += len(chunk)
            yield chunk

    def read(self):
        out = b"".join(self.iter_chunks(None))
        return out

    def close(self):
        self.closed = True


class FakeS3:
    """get_object with Range, IfNoneMatch and IfMatch; logs every call."""

    def __init__(
        self,
        objects: dict[str, bytes],
        break_at: int | None = None,
        breaks: int = 0,
        log_file: Path | None = None,
        delay: float = 0,
    ):
        self.objects = dict(objects)
        self.calls: list[dict] = []
        self.bodies: list[Body] = []
        self.break_at, self.breaks = break_at, breaks
        self.log_file, self.delay = log_file, delay

    def etag(self, key):
        return '"' + hashlib.md5(self.objects[key]).hexdigest() + '"'

    def get_object(self, Bucket, Key, **kw):
        self.calls.append({"Key": Key, **kw})
        if self.log_file:
            with open(self.log_file, "a") as f:
                f.write(f"get {Key} {kw}\n")
        if self.delay:
            time.sleep(self.delay)
        if Key not in self.objects:
            raise ClientError(
                {
                    "Error": {"Code": "NoSuchKey"},
                    "ResponseMetadata": {"HTTPStatusCode": 404},
                },
                "GetObject",
            )
        etag = self.etag(Key)
        if kw.get("IfNoneMatch") == etag:
            raise ClientError(
                {
                    "Error": {"Code": "304", "Message": "Not Modified"},
                    "ResponseMetadata": {"HTTPStatusCode": 304},
                },
                "GetObject",
            )
        if kw.get("IfMatch") not in (None, etag):
            raise ClientError(
                {
                    "Error": {"Code": "PreconditionFailed"},
                    "ResponseMetadata": {"HTTPStatusCode": 412},
                },
                "GetObject",
            )
        data = self.objects[Key]
        if "Range" in kw:
            start, _, end = kw["Range"].removeprefix("bytes=").partition("-")
            data = data[int(start) : int(end) + 1] if end else data[int(start) :]
        break_at = None
        if self.breaks > 0:
            self.breaks -= 1
            break_at = self.break_at
        body = Body(data, break_at)
        self.bodies.append(body)
        return {"Body": body, "ContentLength": len(data), "ETag": etag}

    def head_object(self, Bucket, Key):
        self.calls.append({"Key": Key, "head": True})
        return {"ContentLength": len(self.objects[Key]), "ETag": self.etag(Key)}

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        fake = self

        class Paginator:
            def paginate(self, Bucket, Prefix):
                keys = sorted(k for k in fake.objects if k.startswith(Prefix))
                yield {
                    "Contents": [
                        {"Key": k, "ETag": fake.etag(k), "Size": len(fake.objects[k])}
                        for k in keys
                    ]
                }

        return Paginator()


def gets(s3):
    return [c for c in s3.calls if not c.get("head")]


def ledger_rows():
    con = s3_cache._ledger()
    try:
        return con.execute(
            "SELECT state, bytes, key, override FROM egress ORDER BY id"
        ).fetchall()
    finally:
        con.close()


# ------------------------------------------------------------ hits and misses


def test_raw_key_downloads_once_and_links_dest(tmp_path):
    data = b"zip bytes " * 100
    key = raw_key(data)
    s3 = FakeS3({key: data})
    a = s3_cache.fetch(s3, BUCKET, key, tmp_path / "a" / "map.zip")
    b = s3_cache.fetch(s3, BUCKET, key, tmp_path / "b" / "map.zip")
    assert (a.hit, b.hit) == (False, True)
    assert len(s3.calls) == 1  # the hit made no request at all
    cached = s3_cache.object_path(s3_cache.cache_root(), BUCKET, key)
    assert a.path.read_bytes() == data and b.path.read_bytes() == data
    assert a.path.stat().st_ino == b.path.stat().st_ino == cached.stat().st_ino
    assert cached.stat().st_mode & 0o777 == 0o444
    a.path.unlink()  # the caller owns its link
    b.path.unlink()
    assert cached.read_bytes() == data
    assert s3_cache.used_today() == len(data)  # the hit cost nothing
    assert [r[0] for r in ledger_rows()] == ["done", "hit"]


def test_download_file_is_a_drop_in(tmp_path):
    data = b"x" * 10
    key = raw_key(data, "doc.pdf")
    dest = tmp_path / "doc.pdf"
    assert s3_cache.download_file(FakeS3({key: data}), BUCKET, key, dest) == dest
    assert dest.read_bytes() == data


def test_existing_dest_is_replaced(tmp_path):
    data = b"new"
    key = raw_key(data)
    dest = tmp_path / "f"
    dest.write_bytes(b"old")
    s3_cache.download_file(FakeS3({key: data}), BUCKET, key, dest)
    assert dest.read_bytes() == b"new"


def test_writing_into_a_cached_file_fails(tmp_path):
    data = b"abc"
    key = raw_key(data)
    dest = s3_cache.download_file(FakeS3({key: data}), BUCKET, key, tmp_path / "f")
    if os.geteuid() == 0:
        pytest.skip("root ignores file modes")
    with pytest.raises(PermissionError):
        dest.open("ab")


def test_changing_key_is_revalidated_with_its_etag(tmp_path):
    s3 = FakeS3({PARQUET_KEY: b"version 1"})
    first = s3_cache.fetch(s3, BUCKET, PARQUET_KEY, tmp_path / "1.parquet")
    second = s3_cache.fetch(s3, BUCKET, PARQUET_KEY, tmp_path / "2.parquet")
    assert (first.hit, second.hit) == (False, True)
    assert second.etag == first.etag == s3.etag(PARQUET_KEY)
    assert s3.calls[1]["IfNoneMatch"] == first.etag  # a 304, no body
    s3.objects[PARQUET_KEY] = b"version 2, re-ingested"
    third = s3_cache.fetch(s3, BUCKET, PARQUET_KEY, tmp_path / "3.parquet")
    assert not third.hit and third.path.read_bytes() == b"version 2, re-ingested"
    assert third.etag == s3.etag(PARQUET_KEY)
    assert first.path.read_bytes() == b"version 1"  # an earlier link keeps its bytes
    assert s3_cache.used_today() == len(b"version 1") + len(b"version 2, re-ingested")


def test_fetch_without_dest_returns_the_cached_file():
    data = b"abc"
    key = raw_key(data)
    f = s3_cache.fetch(FakeS3({key: data}), BUCKET, key)
    assert f.path == s3_cache.object_path(s3_cache.cache_root(), BUCKET, key)


def test_sha256_mismatch_caches_nothing(tmp_path):
    key = raw_key(b"what the key says")
    s3 = FakeS3({key: b"something else"})
    with pytest.raises(CorruptDownload):
        s3_cache.fetch(s3, BUCKET, key, tmp_path / "f")
    assert not s3_cache.object_path(s3_cache.cache_root(), BUCKET, key).exists()
    assert not (tmp_path / "f").exists()
    assert not list((s3_cache.cache_root() / "tmp").glob("*.part"))


def test_broken_stream_is_resumed_with_a_range(tmp_path):
    data = bytes(range(100))
    key = raw_key(data)
    s3 = FakeS3({key: data}, break_at=30, breaks=1)
    f = s3_cache.fetch(s3, BUCKET, key, tmp_path / "f")
    assert f.path.read_bytes() == data
    assert s3.calls[1]["Range"] == "bytes=30-" and s3.calls[1]["IfMatch"] == s3.etag(
        key
    )
    assert s3_cache.used_today() == len(data)


def test_a_stream_that_keeps_breaking_is_charged_what_it_got(tmp_path):
    data = bytes(range(100))
    key = raw_key(data)
    s3 = FakeS3({key: data}, break_at=9, breaks=99)
    with pytest.raises(ResponseStreamingError):
        s3_cache.fetch(s3, BUCKET, key, tmp_path / "f")
    # Each attempt read 9 bytes (3-byte chunks) before breaking.
    assert s3_cache.used_today() == 9 * (s3_cache.RESUMES + 1)
    assert not s3_cache.object_path(s3_cache.cache_root(), BUCKET, key).exists()


# --------------------------------------------------------------------- the cap


def test_cap_raises_before_reading_the_body(tmp_path, monkeypatch):
    monkeypatch.setenv("ROCKTALK_S3_DAILY_GB", str(50 / s3_cache.GB))  # 50 bytes
    data = b"y" * 80
    key = raw_key(data)
    s3 = FakeS3({key: data})
    with pytest.raises(EgressCapExceeded, match="ROCKTALK_ALLOW_EGRESS=1"):
        s3_cache.fetch(s3, BUCKET, key, tmp_path / "f")
    assert s3.bodies[0].read_bytes == 0 and s3.bodies[0].closed
    assert ledger_rows() == []
    assert not (tmp_path / "f").exists()


def test_cap_counts_every_worktree_together(tmp_path, monkeypatch):
    monkeypatch.setenv("ROCKTALK_S3_DAILY_GB", str(100 / s3_cache.GB))
    one, two = b"a" * 60, b"b" * 60
    s3 = FakeS3({raw_key(one): one, raw_key(two): two})
    s3_cache.fetch(s3, BUCKET, raw_key(one), tmp_path / "1")
    with pytest.raises(EgressCapExceeded):
        s3_cache.fetch(s3, BUCKET, raw_key(two), tmp_path / "2")
    s3_cache.fetch(
        s3, BUCKET, raw_key(one), tmp_path / "3"
    )  # hits stay free under the cap


def test_cap_is_not_an_exception_scripts_would_swallow():
    assert issubclass(EgressCapExceeded, BaseException)
    assert not issubclass(EgressCapExceeded, Exception)
    e = pickle.loads(pickle.dumps(EgressCapExceeded("cap")))  # crosses process pools
    assert str(e) == "cap"


def test_override_goes_past_the_cap_and_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("ROCKTALK_S3_DAILY_GB", str(10 / s3_cache.GB))
    monkeypatch.setenv("ROCKTALK_ALLOW_EGRESS", "1")
    data = b"z" * 40
    key = raw_key(data)
    s3_cache.fetch(FakeS3({key: data}), BUCKET, key, tmp_path / "f")
    assert ledger_rows() == [("done", 40, key, 1)]


def test_in_aws_keeps_no_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("ROCKTALK_IN_AWS", "1")
    monkeypatch.setenv("ROCKTALK_S3_DAILY_GB", "0")
    data = b"free in-region"
    key = raw_key(data)
    s3 = FakeS3({key: data})
    s3_cache.fetch(s3, BUCKET, key, tmp_path / "f")
    s3_cache.fetch(s3, BUCKET, key, tmp_path / "g")
    assert ledger_rows() == []


def test_charge_counts_a_range_read(monkeypatch):
    monkeypatch.setenv("ROCKTALK_S3_DAILY_GB", str(100 / s3_cache.GB))
    s3_cache.charge(60, bucket=BUCKET, key="k")
    with pytest.raises(EgressCapExceeded):
        s3_cache.charge(60, bucket=BUCKET, key="k")
    assert s3_cache.used_today() == 60


# ------------------------------------------------------- settings and fallbacks


def test_cache_off_downloads_straight_to_dest(tmp_path, monkeypatch):
    monkeypatch.setenv("ROCKTALK_S3_CACHE", "off")
    monkeypatch.setattr(s3_cache, "DEFAULT_ROOT", str(tmp_path / "ledger-home"))
    data = b"uncached"
    key = raw_key(data)
    s3 = FakeS3({key: data})
    s3_cache.fetch(s3, BUCKET, key, tmp_path / "f")
    s3_cache.fetch(s3, BUCKET, key, tmp_path / "g")
    assert len(s3.calls) == 2
    assert (tmp_path / "g").read_bytes() == data
    assert s3_cache.used_today() == 2 * len(data)  # the cap still applies
    assert not (tmp_path / "ledger-home" / "objects").exists()


def test_object_too_big_for_the_cache_goes_straight_to_dest(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "ROCKTALK_S3_CACHE_GB", str(100 / s3_cache.GB)
    )  # a quarter: 25 bytes
    data = b"q" * 40
    key = raw_key(data)
    f = s3_cache.fetch(FakeS3({key: data}), BUCKET, key, tmp_path / "f")
    assert f.path.read_bytes() == data and f.path.stat().st_nlink == 1
    assert not s3_cache.object_path(s3_cache.cache_root(), BUCKET, key).exists()


def test_copy_when_a_hard_link_is_impossible(tmp_path, monkeypatch):
    def no_link(src, dst):
        raise OSError(errno.EXDEV, "cross-device link")

    data = b"other file system"
    key = raw_key(data)
    s3_cache.fetch(FakeS3({key: data}), BUCKET, key)
    monkeypatch.setattr(s3_cache.os, "link", no_link)
    f = s3_cache.fetch(FakeS3({key: data}), BUCKET, key, tmp_path / "f")
    cached = s3_cache.object_path(s3_cache.cache_root(), BUCKET, key)
    assert f.path.read_bytes() == data and f.path.stat().st_ino != cached.stat().st_ino


def test_segments_that_are_not_file_names():
    root = Path("/c")
    assert s3_cache.object_path(root, "b", "a//b/./../c") == Path(
        "/c/objects/b/a/%empty/b/%dot/%dot%dot/c"
    )
    assert s3_cache.object_path(root, "b", "%empty").name == "%%empty"
    assert s3_cache.object_path(root, "b", "x" * 300).name.startswith("%long-")


def test_is_immutable():
    assert s3_cache.is_immutable(raw_key(b"x"))
    assert s3_cache.is_immutable("ngmdb/p/" + "a" * 64 + "/c47_dvd.zip")
    assert not s3_cache.is_immutable(PARQUET_KEY)
    assert not s3_cache.is_immutable("tiles/features.pmtiles")
    assert not s3_cache.is_immutable("rocktalk/p/" + "a" * 64 + "/x/y.zip")


# ----------------------------------------------------------------- write-through


def test_put_file_content_addressed(tmp_path):
    data = b"just downloaded by download_worker"
    src = tmp_path / "tmpdownload"
    src.write_bytes(data)
    key = raw_key(data)
    assert not s3_cache.put_file(
        BUCKET, key, src, sha256="0" * 64
    )  # wrong hash: refused
    assert s3_cache.put_file(BUCKET, key, src, sha256=hashlib.sha256(data).hexdigest())
    src.unlink()  # the worker cleans up
    s3 = FakeS3({key: data})
    f = s3_cache.fetch(s3, BUCKET, key, tmp_path / "f")
    assert f.hit and s3.calls == [] and f.path.read_bytes() == data


def test_put_file_with_an_etag(tmp_path):
    s3 = FakeS3({PARQUET_KEY: b"fresh parquet"})
    src = tmp_path / "part.parquet"
    src.write_bytes(b"fresh parquet")
    assert not s3_cache.put_file(BUCKET, PARQUET_KEY, src)  # no etag: refused
    assert s3_cache.put_file(BUCKET, PARQUET_KEY, src, etag=s3.etag(PARQUET_KEY))
    f = s3_cache.fetch(s3, BUCKET, PARQUET_KEY, tmp_path / "f")
    assert f.hit and s3.calls[0]["IfNoneMatch"] == s3.etag(PARQUET_KEY)


def test_import_parquet_cache(tmp_path):
    old = tmp_path / "rocktalk-parquet"
    old.mkdir()
    s3 = FakeS3(
        {
            "features/dataset_id=d1/part.parquet": b"p1",
            "features/dataset_id=d2/part.parquet": b"p2",
        }
    )
    (old / "d1.parquet").write_bytes(b"p1")
    (old / "d1.etag").write_text(s3.etag("features/dataset_id=d1/part.parquet"))
    (old / "d2.parquet").write_bytes(b"p2")  # no .etag: skipped
    assert s3_cache.import_parquet_cache(old, BUCKET) == (1, 1)
    assert s3_cache.fetch(
        s3, BUCKET, "features/dataset_id=d1/part.parquet", tmp_path / "f"
    ).hit
    assert not s3_cache.fetch(
        s3, BUCKET, "features/dataset_id=d2/part.parquet", tmp_path / "g"
    ).hit


# ------------------------------------------------------------------- eviction


def _cache_three(tmp_path):
    """An old entry, one linked from elsewhere, and a pinned parquet."""
    old, linked = b"o" * 30, b"l" * 30
    s3 = FakeS3({raw_key(old): old, raw_key(linked): linked, PARQUET_KEY: b"p" * 30})
    s3_cache.fetch(s3, BUCKET, raw_key(old))
    s3_cache.fetch(s3, BUCKET, PARQUET_KEY)
    held = s3_cache.fetch(s3, BUCKET, raw_key(linked), tmp_path / "in-use")
    root = s3_cache.cache_root()
    for i, key in enumerate((raw_key(old), PARQUET_KEY, raw_key(linked))):
        t = time.time() - 1000 + i
        os.utime(s3_cache.object_path(root, BUCKET, key), (t, t))
    return root, raw_key(old), raw_key(linked), held


def test_eviction_takes_the_oldest_and_skips_pinned_and_linked(tmp_path):
    root, old, linked, _ = _cache_three(tmp_path)
    r = s3_cache.evict(root, target=0)
    assert r["removed"] == 1
    assert not s3_cache.object_path(root, BUCKET, old).exists()
    assert s3_cache.object_path(root, BUCKET, linked).exists()
    assert s3_cache.object_path(root, BUCKET, PARQUET_KEY).exists()
    assert r["shared"] == 30 and r["pinned"] == 30


def test_storing_past_the_cap_evicts(tmp_path, monkeypatch):
    root, old, _, _ = _cache_three(tmp_path)
    monkeypatch.setenv("ROCKTALK_S3_CACHE_GB", str(400 / s3_cache.GB))
    new = b"n" * 90
    s3_cache.fetch(
        FakeS3({raw_key(new): new}), BUCKET, raw_key(new)
    )  # 180 of 400 bytes
    assert s3_cache.object_path(root, BUCKET, old).exists()
    monkeypatch.setenv("ROCKTALK_S3_CACHE_GB", str(150 / s3_cache.GB))
    newer = b"m" * 30
    s3_cache.fetch(FakeS3({raw_key(newer): newer}), BUCKET, raw_key(newer))
    assert not s3_cache.object_path(root, BUCKET, old).exists()  # least recently used
    assert s3_cache.object_path(root, BUCKET, raw_key(newer)).exists()


def test_a_hit_is_evicted_last():
    a, b = b"a" * 30, b"b" * 30
    s3 = FakeS3({raw_key(a): a, raw_key(b): b})
    root = s3_cache.cache_root()
    for i, data in enumerate((a, b)):
        s3_cache.fetch(s3, BUCKET, raw_key(data))
        t = time.time() - 1000 + i
        os.utime(s3_cache.object_path(root, BUCKET, raw_key(data)), (t, t))
    s3_cache.fetch(s3, BUCKET, raw_key(a))  # a, the older, is used again
    s3_cache.evict(root, target=30)
    assert s3_cache.object_path(root, BUCKET, raw_key(a)).exists()
    assert not s3_cache.object_path(root, BUCKET, raw_key(b)).exists()


def test_an_entry_evicted_under_a_hit_is_fetched_again(tmp_path, monkeypatch):
    data = b"evicted between the check and the link"
    key = raw_key(data)
    s3 = FakeS3({key: data})
    s3_cache.fetch(s3, BUCKET, key)
    real_link = s3_cache._link
    calls = []

    def racy_link(src, dest):
        if not calls:
            calls.append(1)
            src.unlink()  # another process evicts it now
        return real_link(src, dest)

    monkeypatch.setattr(s3_cache, "_link", racy_link)
    f = s3_cache.fetch(s3, BUCKET, key, tmp_path / "f")
    assert f.path.read_bytes() == data and len(s3.calls) == 2


def test_stale_partial_downloads_are_cleaned(tmp_path):
    root = s3_cache.cache_root()
    (root / "tmp").mkdir(parents=True)
    stale, fresh = root / "tmp" / "a.part", root / "tmp" / "b.part"
    stale.write_bytes(b"x")
    fresh.write_bytes(b"y")
    t = time.time() - 2 * s3_cache.STALE_PART_SECONDS
    os.utime(stale, (t, t))
    s3_cache.evict(root)
    assert not stale.exists() and fresh.exists()


# ----------------------------------------------------- several processes at once
# Spawned, not forked (the test process may have threads), so each child gets
# the test's cache settings explicitly.


def _env():
    return {k: v for k, v in os.environ.items() if k.startswith("ROCKTALK_")}


def _fetch_in_child(env, key, data, log_file, dest):
    os.environ.update(env)
    s3 = FakeS3({key: data}, log_file=log_file, delay=0.5)
    s3_cache.fetch(s3, BUCKET, key, dest)


def test_concurrent_processes_download_once(tmp_path):
    data = b"one download for everyone" * 100
    key = raw_key(data)
    log_file = tmp_path / "gets.log"
    ctx = multiprocessing.get_context("spawn")
    procs = [
        ctx.Process(
            target=_fetch_in_child,
            args=(_env(), key, data, log_file, tmp_path / f"d{i}"),
        )
        for i in range(6)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    assert len(log_file.read_text().splitlines()) == 1
    for i in range(6):
        assert (tmp_path / f"d{i}").read_bytes() == data
    assert s3_cache.used_today() == len(data)


def _reserve_in_child(env, n, results):
    os.environ.update(env)
    try:
        s3_cache.reserve(n, bucket=BUCKET, key="k")
        results.put(True)
    except EgressCapExceeded:
        results.put(False)
    except Exception as e:  # report it, rather than leave the parent waiting
        results.put(f"{type(e).__name__}: {e}")


def test_concurrent_reservations_never_pass_the_cap(monkeypatch):
    monkeypatch.setenv("ROCKTALK_S3_DAILY_GB", str(300 / s3_cache.GB))
    ctx = multiprocessing.get_context("spawn")
    results = ctx.Queue()
    procs = [
        ctx.Process(target=_reserve_in_child, args=(_env(), 100, results))
        for _ in range(6)
    ]
    for p in procs:
        p.start()
    got = [results.get(timeout=60) for _ in procs]
    for p in procs:
        p.join(60)
    assert sorted(map(str, got)) == ["False"] * 3 + ["True"] * 3
    assert s3_cache.used_today() == 300


# ------------------------------------------------------------------------ CLI


def test_stats_report(tmp_path):
    data = b"s" * 1000
    key = raw_key(data)
    s3 = FakeS3({key: data})
    s3_cache.fetch(s3, BUCKET, key, tmp_path / "a")
    s3_cache.fetch(s3, BUCKET, key, tmp_path / "b")
    out = s3_cache.stats_report(7)
    assert "pulled in     1 downloads" in out and "(1 hits)" in out
    assert "Today, by worktree and script:" in out
    assert "Cache " in out and "in 1 files" in out


def test_human():
    assert s3_cache.human(1.234e9) == "1.23 GB"
    assert s3_cache.human(242539) == "243 kB"
    assert s3_cache.human(25e9) == "25 GB"
    assert s3_cache.human(12) == "12 B"


# ---------------------------------------------------------------- zip members


def _gis_zip(path: Path) -> bytes:
    """A GIS-style zip: a pamphlet PDF, 12 MB of incompressible raster, a
    plate PDF, and a folder entry."""
    import zipfile

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Pamphlet.PDF", b"%PDF-1.4 pamphlet " * 500, zipfile.ZIP_DEFLATED)
        zf.writestr("data/", b"")
        zf.writestr("data/raster.tif", os.urandom(12_000_000), zipfile.ZIP_STORED)
        zf.writestr("data/plate.pdf", b"%PDF-1.4 plate " * 300, zipfile.ZIP_DEFLATED)
    return path.read_bytes()


def _is_pdf(e):
    return e.filename.lower().endswith(".pdf")


def test_zip_members_reads_only_the_selected_members(tmp_path):
    from descriptions import extract_pdf_dmu

    data = _gis_zip(tmp_path / "gis.zip")
    key = raw_key(data, "gis.zip")
    s3 = FakeS3({key: data})
    got = list(s3_cache.zip_members(s3, BUCKET, key, tmp_path / "out", select=_is_pdf))
    (tmp_path / "local").mkdir()
    want = extract_pdf_dmu.pdf_members(tmp_path / "gis.zip", tmp_path / "local")
    assert [(e.filename, p.name) for e, p in got] == [(m, p.name) for m, p in want]
    for (_, mine), (_, theirs) in zip(got, want):
        assert mine.read_bytes() == theirs.read_bytes()
    assert s3_cache.used_today() < len(data) / 2  # not the 12 MB raster
    assert all(c.get("Range") for c in gets(s3))  # never the whole object
    # Again, into another temp dir: the index and the members are cached.
    n = len(s3.calls)
    again = list(
        s3_cache.zip_members(s3, BUCKET, key, tmp_path / "out2", select=_is_pdf)
    )
    assert len(s3.calls) == n
    assert [p.read_bytes() for _, p in again] == [p.read_bytes() for _, p in got]
    assert [e.filename for e in s3_cache.zip_entries(s3, BUCKET, key)] == [
        "Pamphlet.PDF",
        "data/",
        "data/raster.tif",
        "data/plate.pdf",
    ]


def test_zip_members_reads_ahead_no_further_than_a_small_member(tmp_path):
    import zipfile

    path = tmp_path / "pkg.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("meta.xml", b"<metadata/>" * 50, zipfile.ZIP_DEFLATED)
        zf.writestr("data/raster.tif", os.urandom(12_000_000), zipfile.ZIP_STORED)
    data = path.read_bytes()
    key = raw_key(data, "pkg.zip")
    s3 = FakeS3({key: data})
    [(_, got)] = list(
        s3_cache.zip_members(
            s3, BUCKET, key, tmp_path / "out", select=lambda e: e.filename == "meta.xml"
        )
    )
    assert got.read_bytes() == b"<metadata/>" * 50
    # The zip's index and one block for the member, not the 4 MiB readahead
    # (most of which would be raster).
    assert s3_cache.used_today() < remote_zip.READAHEAD_BLOCKS * remote_zip.BLOCK / 4


def test_zip_members_uses_a_cached_whole_zip(tmp_path):
    data = _gis_zip(tmp_path / "gis.zip")
    key = raw_key(data, "gis.zip")
    s3 = FakeS3({key: data})
    s3_cache.fetch(s3, BUCKET, key)  # an ingest cached it whole
    n = len(s3.calls)
    got = list(
        s3_cache.zip_members(
            s3,
            BUCKET,
            key,
            tmp_path / "out",
            select=_is_pdf,
            name=lambda e: f"m{e.index}.pdf",
        )
    )
    assert len(s3.calls) == n
    assert [p.name for _, p in got] == ["m0.pdf", "m3.pdf"]


def test_zip_members_is_lazy(tmp_path):
    data = _gis_zip(tmp_path / "gis.zip")
    key = raw_key(data, "gis.zip")
    s3 = FakeS3({key: data})
    it = s3_cache.zip_members(s3, BUCKET, key, tmp_path / "out", select=_is_pdf)
    first, _ = next(it)
    it.close()  # a DMU found in the first PDF
    assert first.filename == "Pamphlet.PDF"
    assert not (tmp_path / "out" / "member_3.pdf").exists()


def test_zip_member_cap(tmp_path, monkeypatch):
    data = _gis_zip(tmp_path / "gis.zip")
    key = raw_key(data, "gis.zip")
    monkeypatch.setenv("ROCKTALK_S3_DAILY_GB", str(1000 / s3_cache.GB))
    with pytest.raises(EgressCapExceeded):
        list(
            s3_cache.zip_members(
                FakeS3({key: data}), BUCKET, key, tmp_path / "o", select=_is_pdf
            )
        )


def test_zip_pdfs_skips_a_bad_zip(tmp_path, caplog):
    from descriptions import extract_pdf_dmu

    data = b"not a zip at all" * 100
    key = raw_key(data, "broken.zip")
    ref = {"id": "r1", "storage_key": key}
    out = tmp_path / "o"
    out.mkdir()
    assert list(extract_pdf_dmu.zip_pdfs(FakeS3({key: data}), BUCKET, ref, out)) == []
    assert "cannot read zip" in caplog.text


def test_zip_pdfs_names_members_like_pdf_members(tmp_path):
    from descriptions import extract_pdf_dmu

    data = _gis_zip(tmp_path / "gis.zip")
    key = raw_key(data, "gis.zip")
    out = tmp_path / "o"
    out.mkdir()
    got = list(
        extract_pdf_dmu.zip_pdfs(
            FakeS3({key: data}), BUCKET, {"id": "r", "storage_key": key}, out
        )
    )
    assert [(m, p.name) for m, p in got] == [
        ("Pamphlet.PDF", "member_0.pdf"),
        ("data/plate.pdf", "member_3.pdf"),
    ]


# ----------------------------------------------------------------------- sync


def test_sync_downloads_only_what_changed():
    s3 = FakeS3(
        {
            "features/dataset_id=a/part.parquet": b"a1",
            "features/dataset_id=b/part.parquet": b"b1",
            "rocktalk/x/" + "0" * 64 + "/skip.zip": b"not under the prefix",
        }
    )
    assert s3_cache.sync(s3, BUCKET, ["features/"]) == {
        "unchanged": 0,
        "fetched": 2,
        "bytes": 4,
    }
    n = len(s3.calls)
    assert s3_cache.sync(s3, BUCKET, ["features/"])["unchanged"] == 2
    assert len(s3.calls) == n  # the listing was enough
    s3.objects["features/dataset_id=b/part.parquet"] = b"b2, re-ingested"
    assert s3_cache.sync(s3, BUCKET, ["features/"]) == {
        "unchanged": 1,
        "fetched": 1,
        "bytes": 15,
    }
    root = s3_cache.cache_root()
    assert (
        s3_cache.object_path(
            root, BUCKET, "features/dataset_id=b/part.parquet"
        ).read_bytes()
        == b"b2, re-ingested"
    )
