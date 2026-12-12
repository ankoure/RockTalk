"""rocktalk/cdn.py: signed CloudFront URLs for the raw downloads, and how
rocktalk/s3_cache.py reads through them: recorded but not charged to the S3
egress cap, with S3 as the fallback."""

import base64
import hashlib
import logging
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import cdn
import s3_cache
from test_s3_cache import BUCKET, PARQUET_KEY, FakeS3, gets, ledger_rows, raw_key

SITE = "https://maps.example"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
)


class FakeResponse:
    def __init__(self, status, data=b"", headers=None, break_at=None):
        self.status_code, self.reason = status, "reason"
        self.data, self.break_at, self.closed = data, break_at, False
        self.headers = {"Content-Length": str(len(data)), **(headers or {})}

    def iter_content(self, size):
        for i in range(0, len(self.data), 3):
            if self.break_at is not None and i >= self.break_at:
                raise requests.exceptions.ChunkedEncodingError("connection reset")
            yield self.data[i : i + 3]

    def close(self):
        self.closed = True


class FakeSession:
    """Answers GETs for the keys of ``objects``, with Range and If-Match."""

    def __init__(self, objects, status=None, breaks=0, break_at=None):
        self.objects, self.status = objects, status
        self.breaks, self.break_at = breaks, break_at
        self.calls = []

    def request(self, method, url, headers, stream, timeout):
        parts = urlsplit(url)
        self.calls.append({"path": parts.path, "url": url, **headers})
        key = requests.utils.unquote(parts.path.lstrip("/"))
        if self.status:
            return FakeResponse(self.status)
        if key not in self.objects:
            return FakeResponse(403)
        data = self.objects[key]
        etag = '"' + hashlib.md5(data).hexdigest() + '"'
        if headers.get("If-Match") not in (None, etag):
            return FakeResponse(412)
        status = 200
        if "Range" in headers:
            start, _, end = headers["Range"].removeprefix("bytes=").partition("-")
            data = data[int(start) : int(end) + 1] if end else data[int(start) :]
            status = 206
        break_at = None
        if self.breaks > 0:
            self.breaks -= 1
            break_at = self.break_at
        return FakeResponse(status, data, {"ETag": etag}, break_at)


def _reader(session, clock=lambda: 1_800_000_000):
    return cdn.CdnReader(SITE, "K123", PEM, session=session, clock=clock)


@pytest.fixture
def through_cdn(monkeypatch):
    """Make s3_cache read raw downloads through a reader over ``session``."""

    # The distribution serves the bucket the scripts are set up for. Other
    # tests' imports can load a workstation's .env, with its BUCKET_NAME.
    monkeypatch.setenv("BUCKET_NAME", BUCKET)

    def use(session):
        reader = _reader(session)
        monkeypatch.setattr(cdn, "reader_from_env", lambda: reader)
        return reader

    return use


def cdn_rows():
    con = s3_cache._ledger()
    try:
        return con.execute(
            "SELECT bytes, key, kind FROM cdn_read ORDER BY id"
        ).fetchall()
    finally:
        con.close()


# ------------------------------------------------------------------ the reader


def test_url_is_signed_for_the_encoded_key_and_expires():
    url = _reader(FakeSession({})).url("rocktalk/p/abc/Bedrock Geology+v2.zip")
    parts = urlsplit(url)
    assert parts.path == "/rocktalk/p/abc/Bedrock%20Geology%2Bv2.zip"
    q = parse_qs(parts.query)
    assert q["Key-Pair-Id"] == ["K123"]
    expires = 1_800_000_000 + cdn.URL_TTL_S
    assert q["Expires"] == [str(expires)]
    # CloudFront checks the signature over the canned policy for this URL.
    resource = f"{SITE}{parts.path}"
    policy = (
        '{"Statement":[{"Resource":"%s","Condition":{"DateLessThan":'
        '{"AWS:EpochTime":%d}}}]}' % (resource, expires)
    )
    signature = base64.b64decode(
        q["Signature"][0].translate(str.maketrans("-_~", "+=/"))
    )
    KEY.public_key().verify(
        signature, policy.encode(), padding.PKCS1v15(), hashes.SHA1()
    )


def test_get_object_reads_like_s3():
    data = b"0123456789"
    session = FakeSession({"rocktalk/p/abc/m.zip": data})
    resp = _reader(session).get_object(Bucket=BUCKET, Key="rocktalk/p/abc/m.zip")
    assert (resp["ContentLength"], resp["Via"]) == (10, "cdn")
    assert resp["Body"].read() == data
    part = _reader(session).get_object(
        Bucket=BUCKET,
        Key="rocktalk/p/abc/m.zip",
        Range="bytes=2-4",
        IfMatch=resp["ETag"],
    )
    assert part["Body"].read() == b"234"
    assert session.calls[-1]["Accept-Encoding"] == "identity"


@pytest.mark.parametrize("status", [403, 404, 412, 502])
def test_anything_but_the_object_is_a_cdn_error(status):
    with pytest.raises(cdn.CdnError, match=f"HTTP {status}"):
        _reader(FakeSession({}, status=status)).get_object(Bucket=BUCKET, Key="k")


def test_a_whole_object_for_a_range_is_a_cdn_error():
    class NoRanges(FakeSession):
        def request(self, method, url, headers, stream, timeout):
            return super().request(method, url, {}, stream, timeout)

    with pytest.raises(cdn.CdnError, match="no partial content"):
        _reader(NoRanges({"k": b"abcdef"})).get_object(
            Bucket=BUCKET, Key="k", Range="bytes=0-1"
        )


def test_a_broken_stream_is_a_connection_error():
    session = FakeSession({"k": b"abcdefghi"}, breaks=1, break_at=3)
    body = _reader(session).get_object(Bucket=BUCKET, Key="k")["Body"]
    with pytest.raises(ConnectionError):
        body.read()


def test_reader_from_env(caplog):
    assert cdn.reader_from_env({}) is None
    full = {
        "ROCKTALK_CDN_URL": SITE + "/",
        "ROCKTALK_CDN_KEY_PAIR_ID": "K123",
        "ROCKTALK_CDN_SIGNING_KEY": base64.b64encode(PEM).decode(),
    }
    reader = cdn.reader_from_env(full)
    assert reader.base_url == SITE and cdn.reader_from_env(full) is reader
    with caplog.at_level(logging.WARNING, logger="cdn"):
        assert cdn.reader_from_env({"ROCKTALK_CDN_URL": SITE}) is None
        assert cdn.reader_from_env({**full, "ROCKTALK_CDN_SIGNING_KEY": "!!"}) is None
        not_a_key = base64.b64encode(b"not a key").decode()
        assert (
            cdn.reader_from_env({**full, "ROCKTALK_CDN_SIGNING_KEY": not_a_key}) is None
        )
    assert all("reading from S3" in r.getMessage() for r in caplog.records)
    assert len(caplog.records) == 3


# ------------------------------------------------------------- through the cache


def test_raw_download_comes_through_cloudfront_uncharged(tmp_path, through_cdn):
    data = b"zip bytes " * 100
    key = raw_key(data)
    s3, session = FakeS3({key: data}), FakeSession({key: data})
    through_cdn(session)
    got = s3_cache.fetch(s3, BUCKET, key, tmp_path / "m.zip")
    assert got.path.read_bytes() == data and not got.hit
    assert gets(s3) == [] and len(session.calls) == 1
    assert ledger_rows() == [] and s3_cache.used_today() == 0
    assert cdn_rows() == [(len(data), key, "object")]
    assert s3_cache.cdn_used_this_month() == len(data)
    # Cached like any raw download: the next read asks no one.
    assert s3_cache.fetch(s3, BUCKET, key, tmp_path / "again.zip").hit
    assert len(session.calls) == 1
    assert "through CloudFront" in s3_cache.stats_report(1)


def test_other_keys_and_other_places_still_read_s3(tmp_path, through_cdn, monkeypatch):
    data = b"zip bytes " * 10
    key = raw_key(data)
    s3 = FakeS3({key: data, PARQUET_KEY: b"parquet"})
    session = FakeSession({key: data, PARQUET_KEY: b"parquet"})
    through_cdn(session)
    s3_cache.fetch(s3, BUCKET, PARQUET_KEY, tmp_path / "p")  # not a raw download
    monkeypatch.setenv("BUCKET_NAME", "another-bucket")
    s3_cache.fetch(s3, BUCKET, key, tmp_path / "a")
    monkeypatch.setenv("BUCKET_NAME", BUCKET)
    monkeypatch.setenv("ROCKTALK_S3_CACHE", "off")
    monkeypatch.setenv("ROCKTALK_IN_AWS", "1")  # S3 is free and closer there
    s3_cache.fetch(s3, BUCKET, key, tmp_path / "b")
    assert session.calls == [] and len(gets(s3)) == 3


def test_cloudfront_failure_falls_back_to_s3_and_is_charged(
    tmp_path, through_cdn, caplog
):
    data = b"zip bytes " * 10
    key = raw_key(data)
    s3 = FakeS3({key: data})
    through_cdn(FakeSession({}, status=403))
    with caplog.at_level(logging.WARNING, logger="s3_cache"):
        got = s3_cache.fetch(s3, BUCKET, key, tmp_path / "m.zip")
    assert got.path.read_bytes() == data and len(gets(s3)) == 1
    assert ledger_rows() == [("done", len(data), key, 0)] and cdn_rows() == []
    assert any("reading from S3" in r.getMessage() for r in caplog.records)


def test_monthly_cap_sends_reads_back_to_s3(tmp_path, through_cdn, monkeypatch):
    a, b = b"first " * 20, b"second " * 20
    s3 = FakeS3({raw_key(a): a, raw_key(b): b})
    session = FakeSession({raw_key(a): a, raw_key(b): b})
    through_cdn(session)
    monkeypatch.setenv("ROCKTALK_CDN_MONTHLY_GB", str(100 / s3_cache.GB))
    s3_cache.fetch(s3, BUCKET, raw_key(a), tmp_path / "a")
    s3_cache.fetch(s3, BUCKET, raw_key(b), tmp_path / "b")
    assert len(session.calls) == 1 and [c["Key"] for c in gets(s3)] == [raw_key(b)]
    assert s3_cache.used_today() == len(b)


def test_broken_cloudfront_stream_is_resumed_through_cloudfront(tmp_path, through_cdn):
    data = bytes(range(256)) * 4
    key = raw_key(data)
    s3 = FakeS3({key: data})
    session = FakeSession({key: data}, breaks=1, break_at=300)
    through_cdn(session)
    got = s3_cache.fetch(s3, BUCKET, key, tmp_path / "m.zip")
    assert got.path.read_bytes() == data and gets(s3) == []
    assert session.calls[1]["Range"] == "bytes=300-" and "If-Match" in session.calls[1]
    assert cdn_rows() == [(len(data), key, "object")] and ledger_rows() == []


def test_s3_is_charged_for_what_it_resumes(tmp_path, through_cdn):
    data = bytes(range(256)) * 4
    key = raw_key(data)
    s3 = FakeS3({key: data})

    class OnceOnly(FakeSession):
        def request(self, *args, **kwargs):
            if self.calls:
                self.status = 503
            return super().request(*args, **kwargs)

    through_cdn(OnceOnly({key: data}, breaks=1, break_at=300))
    got = s3_cache.fetch(s3, BUCKET, key, tmp_path / "m.zip")
    assert got.path.read_bytes() == data
    assert gets(s3)[0]["Range"] == "bytes=300-"
    assert cdn_rows() == [(300, key, "object")]
    assert ledger_rows() == [("done", len(data) - 300, key, 0)]


def test_range_reads_come_through_cloudfront(through_cdn):
    data = b"0123456789" * 50
    key = raw_key(data)
    s3, session = FakeS3({key: data}), FakeSession({key: data})
    through_cdn(session)
    rf = s3_cache.S3RangeFile(s3, BUCKET, key, size=len(data))
    assert rf._fetch(10, 20) == data[10:20]
    assert gets(s3) == [] and cdn_rows() == [(10, key, "range")]
    session.status = 502  # then S3, charged
    assert rf._fetch(20, 30) == data[20:30]
    assert s3_cache.used_today() == 10 and rf.bytes_fetched == 20
