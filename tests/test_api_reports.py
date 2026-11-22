"""Report jobs (#185): the report table (rocktalk/api/reports.py), the
/reports endpoints, and the worker (rocktalk/api/worker.py).

The store runs on SQLite here, from reports.report_table. Set
ROCKTALK_TEST_PG_URL to a scratch Postgres (a superuser on a throwaway
database, e.g. the postgis/postgis Docker image) to run the same tests on
Postgres, against migrations 016 and 024, in a schema of their own that is
dropped afterwards. Postgres also gets a SKIP LOCKED test.

main.py can't be imported here, so the HTTP tests wire the router into a
small app the way main.py does: behind require_api_key, with the store,
results and limits in app.state. The worker gets a fake compute instead of
main.build_report.
"""

import gzip
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI, Security
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from api.auth import API_KEY_HEADER, ApiKeys, Principal, hash_key, require_api_key
from api.reports import (
    KIND_BBOX, ReportLimits, ReportStore, S3Results, metadata, params_hash, router,
    s3_client, serialize_report, sync_limit_message,
)
from api.worker import Worker

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "rocktalk" / "migrations"

OWNER_A = "5d6f2a40-1b0e-4a8e-9a43-0c2d3a1b0a0a"
OWNER_B = "8c1e7d52-3f4b-4c6d-8e9f-1a2b3c4d5e6f"
KEY_A, KEY_B = "rt_key_a", "rt_key_b"

BOX = {"minx": -111.95, "miny": 33.40, "maxx": -111.85, "maxy": 33.49,
       "classification": None, "geometry": False}
OTHER_BOX = {**BOX, "maxx": -111.80}

REPORT = {"bbox": [-111.95, 33.40, -111.85, 33.49], "geometry": False, "datasets": [{
    "id": "e6a06cc1-9c53-4ae9-be94-f698f0003883", "title": "Phoenix", "authors": None,
    "publisher": "AZGS", "series": None, "publication_date": "2004", "map_scale": "1:24,000",
    "classification": "surficial", "source_url": None, "unit_column": "MapUnit",
    "extent": [-112.0, 33.3, -111.8, 33.5], "feature_count": 120, "feature_count_in_bbox": 3,
    "units": [{"unit_code": "Qal", "feature_count": 3, "unit_id": None,
               "unit_code_norm": "Qal", "name": "Alluvium"}],
}]}


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


# ------------------------------------------------------------------ engines

@pytest.fixture(params=["sqlite", "postgres"])
def engine(request, tmp_path):
    if request.param == "sqlite":
        e = create_engine(f"sqlite:///{tmp_path / 'reports.db'}")
        metadata.create_all(e)
        yield e
        e.dispose()
        return
    url = os.getenv("ROCKTALK_TEST_PG_URL")
    if not url:
        pytest.skip("set ROCKTALK_TEST_PG_URL to run the report store on Postgres")
    schema = f"test_reports_{uuid.uuid4().hex[:8]}"
    admin = create_engine(url)
    with admin.begin() as c:
        c.execute(text('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"'))
        c.execute(text(f"CREATE SCHEMA {schema}"))
    e = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    with e.begin() as c:
        for m in ("016_api_key.sql", "024_report.sql"):
            c.exec_driver_sql((MIGRATIONS / m).read_text())
        for owner in (OWNER_A, OWNER_B):
            c.execute(text("INSERT INTO api_key (id, name, key_prefix, key_hash) "
                           "VALUES (CAST(:id AS uuid), 'test', 'rt_test', :h)"),
                      {"id": owner, "h": hash_key(owner)})
    yield e
    e.dispose()
    with admin.begin() as c:
        c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    admin.dispose()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(engine, clock):
    return ReportStore(engine, clock=clock, reuse_max_age=timedelta(hours=24),
                       stale_after=timedelta(seconds=120), max_attempts=2)


def _done(store, owner=OWNER_A, params=BOX, key="reports/x/result.json.gz", **kw):
    """Submit, claim and finish a report; the finished row."""
    row, _ = store.submit(owner, KIND_BBOX, params, **kw)
    job = store.claim()
    assert job["id"] == row["id"]
    assert store.finish(job, key, 123)
    return store.get(row["id"], owner)


# ------------------------------------------------------------------- hashing

def test_params_hash_identifies_identical_reports():
    h = params_hash(KIND_BBOX, BOX, None)
    assert len(h) == 64
    assert params_hash(KIND_BBOX, dict(reversed(BOX.items())), None) == h   # key order
    assert params_hash(KIND_BBOX, OTHER_BOX, None) != h
    assert params_hash(KIND_BBOX, BOX, "2026-12") != h
    assert params_hash("geopackage", BOX, None) != h


# ------------------------------------------------------------------- submit

def test_submit_queues_a_job(store, clock):
    row, created = store.submit(OWNER_A, KIND_BBOX, BOX)
    assert created
    assert row["status"] == "queued"
    assert row["params"] == BOX
    assert row["params_hash"] == params_hash(KIND_BBOX, BOX, None)
    assert row["created_at"] == clock()
    assert row["attempts"] == 0
    uuid.UUID(row["id"])


def test_identical_submit_returns_the_job_in_flight(store):
    row, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    again, created = store.submit(OWNER_A, KIND_BBOX, BOX)
    assert (again["id"], created) == (row["id"], False)
    store.claim()
    running, created = store.submit(OWNER_A, KIND_BBOX, BOX)
    assert (running["id"], running["status"], created) == (row["id"], "running", False)


def test_another_keys_job_in_flight_is_not_shared(store):
    a, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    b, created = store.submit(OWNER_B, KIND_BBOX, BOX)
    assert created and b["id"] != a["id"]


def test_a_done_report_is_reused(store):
    done = _done(store)
    mine, created = store.submit(OWNER_A, KIND_BBOX, BOX)
    assert (mine["id"], created) == (done["id"], False)

    # Another key gets a done row of its own, pointing at the same file.
    theirs, created = store.submit(OWNER_B, KIND_BBOX, BOX)
    assert not created
    assert theirs["id"] != done["id"]
    assert theirs["api_key_id"] == OWNER_B
    assert theirs["status"] == "done"
    assert (theirs["result_key"], theirs["result_bytes"]) == (done["result_key"], 123)
    assert theirs["reused_from"] == done["id"]
    # ... and gets that row back next time, not another copy.
    again, _ = store.submit(OWNER_B, KIND_BBOX, BOX)
    assert again["id"] == theirs["id"]


def test_reuse_ends_after_the_window(store, clock):
    done = _done(store)
    copy, _ = store.submit(OWNER_B, KIND_BBOX, BOX)
    clock.advance(hours=25)
    row, created = store.submit(OWNER_A, KIND_BBOX, BOX)
    assert created and row["id"] != done["id"]
    # The copy doesn't keep the result alive past its original's window.
    row, created = store.submit(OWNER_B, KIND_BBOX, BOX)
    assert created and row["id"] != copy["id"]


def test_reuse_can_be_turned_off(engine, clock):
    store = ReportStore(engine, clock=clock, reuse_max_age=timedelta(0))
    done = _done(store)
    row, created = store.submit(OWNER_A, KIND_BBOX, BOX)
    assert created and row["id"] != done["id"]


def test_a_named_data_release_is_reused_at_any_age(store, clock):
    done = _done(store, data_release="2026-11")
    clock.advance(days=90)
    row, created = store.submit(OWNER_A, KIND_BBOX, BOX, data_release="2026-11")
    assert (row["id"], created) == (done["id"], False)
    row, created = store.submit(OWNER_A, KIND_BBOX, BOX, data_release="2026-12")
    assert created


def test_a_failed_report_runs_again(store):
    row, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    assert store.fail(store.claim(), "IOException: S3 said no")
    again, created = store.submit(OWNER_A, KIND_BBOX, BOX)
    assert created and again["id"] != row["id"]


# ---------------------------------------------------------- get and list

def test_reports_are_visible_to_their_owner_only(store, clock):
    a1, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    clock.advance(seconds=1)
    a2, _ = store.submit(OWNER_A, KIND_BBOX, OTHER_BOX)
    b1, _ = store.submit(OWNER_B, KIND_BBOX, BOX)

    assert store.get(a1["id"], OWNER_A)["id"] == a1["id"]
    assert store.get(a1["id"], OWNER_B) is None
    assert store.get(b1["id"], OWNER_A) is None
    assert store.get(str(uuid.uuid4()), OWNER_A) is None

    assert [r["id"] for r in store.list(OWNER_A)] == [a2["id"], a1["id"]]   # newest first
    assert [r["id"] for r in store.list(OWNER_A, limit=1, offset=1)] == [a1["id"]]
    assert [r["id"] for r in store.list(OWNER_B)] == [b1["id"]]


# ----------------------------------------------------------- worker side

def test_claim_takes_the_oldest_queued_job(store, clock):
    assert store.claim() is None
    first, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    clock.advance(seconds=1)
    second, _ = store.submit(OWNER_B, KIND_BBOX, OTHER_BOX)

    job = store.claim()
    assert job["id"] == first["id"]
    assert job["status"] == "running"
    assert job["attempts"] == 1
    assert job["started_at"] == job["heartbeat_at"] == clock()
    uuid.UUID(job["claim_id"])
    assert store.claim()["id"] == second["id"]
    assert store.claim() is None


def test_lifecycle_queued_running_done(store, clock):
    row, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    job = store.claim()
    clock.advance(seconds=7)
    metrics = {"files_read": 4, "features_in_bbox": 31, "peak_rss_bytes": 2**28, "other": 1}
    assert store.finish(job, "reports/r/result.json.gz", 999, metrics=metrics)
    done = store.get(row["id"], OWNER_A)
    assert done["status"] == "done"
    assert done["finished_at"] - done["started_at"] == timedelta(seconds=7)
    assert (done["result_key"], done["result_bytes"]) == ("reports/r/result.json.gz", 999)
    assert (done["files_read"], done["features_in_bbox"], done["peak_rss_bytes"]) == (
        4, 31, 2**28)
    assert done["error"] is None


def test_lifecycle_queued_running_failed(store):
    row, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    job = store.claim()
    assert store.fail(job, "x" * 5000, {"files_read": 2})
    failed = store.get(row["id"], OWNER_A)
    assert failed["status"] == "failed"
    assert len(failed["error"]) == 2000
    assert failed["files_read"] == 2
    assert failed["result_key"] is None


def test_writes_need_the_current_claim(store, clock):
    store.submit(OWNER_A, KIND_BBOX, BOX)
    job = store.claim()
    assert not store.finish({**job, "claim_id": str(uuid.uuid4())}, "k", 1)
    clock.advance(seconds=121)
    assert store.sweep_stale() == (1, 0)
    # Swept away: the old worker can't finish or heartbeat it any more.
    assert not store.heartbeat(job)
    assert not store.finish(job, "k", 1)
    rerun = store.claim()
    assert rerun["id"] == job["id"] and rerun["claim_id"] != job["claim_id"]
    assert store.finish(rerun, "k", 1)


def test_heartbeats_keep_a_job_running(store, clock):
    store.submit(OWNER_A, KIND_BBOX, BOX)
    job = store.claim()
    for _ in range(5):
        clock.advance(seconds=100)
        assert store.heartbeat(job)
    assert store.sweep_stale() == (0, 0)


def test_a_quiet_job_is_retried_then_failed(store, clock):
    row, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    store.claim()
    clock.advance(seconds=121)
    assert store.sweep_stale() == (1, 0)
    queued = store.get(row["id"], OWNER_A)
    assert (queued["status"], queued["attempts"], queued["claim_id"]) == ("queued", 1, None)

    assert store.claim()["attempts"] == 2
    clock.advance(seconds=121)
    assert store.sweep_stale() == (0, 1)
    failed = store.get(row["id"], OWNER_A)
    assert failed["status"] == "failed"
    assert "2 times" in failed["error"]


def test_release_puts_a_job_back_without_counting_it(store):
    row, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    job = store.claim()
    assert store.release(job)
    back = store.get(row["id"], OWNER_A)
    assert (back["status"], back["attempts"], back["started_at"], back["claim_id"]) == (
        "queued", 0, None, None)
    assert store.claim()["attempts"] == 1


def test_find_result_finds_an_identical_report_done_meanwhile(store, clock):
    store.submit(OWNER_A, KIND_BBOX, BOX)
    clock.advance(seconds=1)
    store.submit(OWNER_B, KIND_BBOX, BOX)
    a = store.claim()
    b = store.claim()
    assert store.find_result(b) is None
    store.finish(a, "reports/a/result.json.gz", 50)
    assert store.find_result(b)["id"] == a["id"]
    assert store.find_result(a) is None   # not itself


def test_claim_skips_rows_another_worker_holds(engine, store, clock):
    if engine.dialect.name != "postgresql":
        pytest.skip("SKIP LOCKED is Postgres's")
    first, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    clock.advance(seconds=1)
    second, _ = store.submit(OWNER_A, KIND_BBOX, OTHER_BOX)
    with engine.connect() as other:
        other.execute(text("SELECT id FROM report WHERE id = CAST(:id AS uuid) FOR UPDATE"),
                      {"id": first["id"]})
        assert store.claim()["id"] == second["id"]
        other.rollback()
    assert store.claim()["id"] == first["id"]


# ------------------------------------------------------------------ results

class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[(Bucket, Key)] = (Body, kw)

    def generate_presigned_url(self, op, Params, ExpiresIn):
        assert op == "get_object"
        return f"https://s3.example/{Params['Bucket']}/{Params['Key']}?X-Amz-Expires={ExpiresIn}"


def test_results_are_stored_gzipped_and_linked(clock):
    s3 = FakeS3()
    results = S3Results(s3, "bucket", url_expires_s=600, clock=clock)
    key, size = results.put("abc", b'{"a": 1}')
    assert key == "reports/abc/result.json.gz"
    body, kw = s3.objects[("bucket", key)]
    assert gzip.decompress(body) == b'{"a": 1}' and size == len(body)
    assert kw == {"ContentType": "application/json", "ContentEncoding": "gzip"}
    url, expires = results.url(key)
    assert url == "https://s3.example/bucket/reports/abc/result.json.gz?X-Amz-Expires=600"
    assert expires == clock() + timedelta(seconds=600)


def test_presigned_links_are_sigv4():
    boto3 = pytest.importorskip("boto3")
    session = boto3.Session(aws_access_key_id="AKIDEXAMPLE", aws_secret_access_key="secret")
    results = S3Results(s3_client(session, "us-east-1"), "bucket", url_expires_s=900)
    url, _ = results.url("reports/abc/result.json.gz")   # signed locally; no request
    assert url.startswith("https://bucket.s3.amazonaws.com/reports/abc/result.json.gz?")
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url
    assert "X-Amz-Expires=900" in url


def test_serialized_report_is_what_report_sends():
    out = json.loads(serialize_report(REPORT))
    assert out == REPORT
    assert "features" not in out["datasets"][0]   # left out without geometry


def test_sync_limit_message_points_to_jobs():
    msg = sync_limit_message(143, 75)
    assert "143 maps" in msg and "up to 75" in msg and "POST /reports" in msg


# --------------------------------------------------------------------- HTTP

@pytest.fixture
def s3():
    return FakeS3()


@pytest.fixture
def client(store, s3, clock):
    callers = {hash_key(KEY_A): Principal(OWNER_A, "a"), hash_key(KEY_B): Principal(OWNER_B, "b")}
    app = FastAPI()
    app.state.api_keys = ApiKeys(callers.get)
    app.state.reports = store
    app.state.report_results = S3Results(s3, "bucket", clock=clock)
    app.state.report_limits = ReportLimits(geometry_max_area_km2=1000)
    api = APIRouter(dependencies=[Security(require_api_key)])
    api.include_router(router)
    app.include_router(api)
    return TestClient(app)


A = {API_KEY_HEADER: KEY_A}
B = {API_KEY_HEADER: KEY_B}
BODY = {k: v for k, v in BOX.items() if v is not None}


def test_post_queues_and_points_to_the_job(client):
    r = client.post("/reports", json=BODY, headers=A)
    assert r.status_code == 202
    job = r.json()
    assert job["status"] == "queued"
    assert job["kind"] == "bbox_report"
    assert job["params"] == BOX
    assert job["download_url"] is None and job["started_at"] is None
    assert r.headers["location"] == f"http://testserver/reports/{job['id']}"

    again = client.post("/reports", json=BODY, headers=A)
    assert again.status_code == 200
    assert again.json()["id"] == job["id"]


@pytest.mark.parametrize("body, status", [
    ({**BODY, "maxx": BODY["minx"]}, 400),                        # empty box
    ({**BODY, "minx": -200}, 422),                                # out of range
    ({**BODY, "geom": True}, 422),                                # unknown field
    ({**BODY, "classification": "lunar"}, 422),
    ({"minx": -112, "miny": 33, "maxx": -111, "maxy": 34, "geometry": True}, 400),  # > 1,000 km²
])
def test_post_rejects_bad_parameters(client, body, status):
    r = client.post("/reports", json=body, headers=A)
    assert r.status_code == status, r.text


def test_post_accepts_a_state_sized_summary(client):
    utah = {"minx": -114.05, "miny": 37.0, "maxx": -109.04, "maxy": 42.0}
    assert client.post("/reports", json=utah, headers=A).status_code == 202
    small_geometry = {**BODY, "geometry": True}
    assert client.post("/reports", json=small_geometry, headers=A).status_code == 202


def test_reports_need_a_key(client):
    assert client.post("/reports", json=BODY).status_code == 401
    assert client.get("/reports").status_code == 401


def test_one_key_cant_read_anothers_report(client):
    job = client.post("/reports", json=BODY, headers=A).json()
    assert client.get(f"/reports/{job['id']}", headers=A).status_code == 200
    r = client.get(f"/reports/{job['id']}", headers=B)
    assert r.status_code == 404
    assert r.json() == {"detail": "report not found"}
    assert client.get("/reports", headers=B).json()["reports"] == []
    assert client.get("/reports/not-a-uuid", headers=A).status_code == 404


def test_list_is_newest_first(client, clock):
    first = client.post("/reports", json=BODY, headers=A).json()
    clock.advance(seconds=1)
    second = client.post("/reports", json={**BODY, "geometry": True}, headers=A).json()
    listing = client.get("/reports", headers=A).json()
    assert [j["id"] for j in listing["reports"]] == [second["id"], first["id"]]
    assert (listing["limit"], listing["offset"]) == (50, 0)
    assert client.get("/reports", params={"limit": 0}, headers=A).status_code == 422


def test_done_report_has_a_download_link(client, store, clock):
    job = client.post("/reports", json=BODY, headers=A).json()
    clock.advance(seconds=3)
    claimed = store.claim()
    clock.advance(seconds=5)
    store.finish(claimed, f"reports/{job['id']}/result.json.gz", 2048)
    got = client.get(f"/reports/{job['id']}", headers=A).json()
    assert got["status"] == "done"
    assert got["download_url"].startswith(f"https://s3.example/bucket/reports/{job['id']}/")
    assert got["download_expires_at"] is not None
    assert (got["queue_seconds"], got["run_seconds"], got["result_bytes"]) == (3.0, 5.0, 2048)
    assert got["attempts"] == 1


def test_failed_report_shows_its_error(client, store):
    job = client.post("/reports", json=BODY, headers=A).json()
    store.fail(store.claim(), "IOException: HTTP 403")
    got = client.get(f"/reports/{job['id']}", headers=A).json()
    assert (got["status"], got["error"], got["download_url"]) == (
        "failed", "IOException: HTTP 403", None)


# ------------------------------------------------------------------- worker

class FakeCompute:
    """Stands in for main.build_report + serialize_report."""

    def __init__(self, body=REPORT, error=None, gate=None, before=None):
        self.body, self.error, self.gate, self.before = body, error, gate, before
        self.calls = []

    def __call__(self, params, stats):
        self.calls.append(params)
        if self.before:
            self.before()
        if self.gate:
            self.gate.wait(10)
        if self.error:
            raise self.error
        stats.update(files_read=3, features_in_bbox=3)
        return serialize_report(self.body)


def _worker(store, s3, compute, **kw):
    return Worker(store, S3Results(s3, "bucket"), compute, **kw)


def test_worker_with_nothing_queued(store, s3):
    assert not _worker(store, s3, FakeCompute()).run_one()


def test_worker_runs_a_job_end_to_end(client, store, s3):
    """POST -> queued; the worker -> done; GET -> a link to the result."""
    job = client.post("/reports", json=BODY, headers=A).json()
    compute = FakeCompute()
    assert _worker(store, s3, compute).run_one()
    assert compute.calls == [BOX]

    got = client.get(f"/reports/{job['id']}", headers=A).json()
    assert got["status"] == "done"
    key = f"reports/{job['id']}/result.json.gz"
    assert got["download_url"].startswith(f"https://s3.example/bucket/{key}")
    body, _ = s3.objects[("bucket", key)]
    assert json.loads(gzip.decompress(body)) == REPORT
    assert got["result_bytes"] == len(body)
    row = store.get(job["id"], OWNER_A)
    assert (row["files_read"], row["features_in_bbox"]) == (3, 3)
    assert row["peak_rss_bytes"] > 0


def test_worker_records_a_failure(client, store, s3):
    job = client.post("/reports", json=BODY, headers=A).json()
    compute = FakeCompute(error=RuntimeError("IO Error: no such file\nmore detail"))
    assert _worker(store, s3, compute).run_one()
    got = client.get(f"/reports/{job['id']}", headers=A).json()
    assert got["status"] == "failed"
    assert got["error"] == "RuntimeError: IO Error: no such file"
    assert not s3.objects


def test_worker_reuses_an_identical_result(store, s3, clock):
    store.submit(OWNER_A, KIND_BBOX, BOX)
    clock.advance(seconds=1)
    store.submit(OWNER_B, KIND_BBOX, BOX)
    compute = FakeCompute()
    worker = _worker(store, s3, compute)
    assert worker.run_one() and worker.run_one()
    assert len(compute.calls) == 1
    a, b = store.list(OWNER_A)[0], store.list(OWNER_B)[0]
    assert b["status"] == "done"
    assert (b["result_key"], b["reused_from"]) == (a["result_key"], a["id"])


def test_worker_heartbeats_while_a_job_runs(store, s3, clock):
    row, _ = store.submit(OWNER_A, KIND_BBOX, BOX)

    def slow():
        clock.advance(seconds=60)
        time.sleep(1.3)

    assert _worker(store, s3, FakeCompute(before=slow), heartbeat_s=0.5).run_one()
    done = store.get(row["id"], OWNER_A)
    assert done["status"] == "done"
    assert done["heartbeat_at"] > done["started_at"]


def test_stopping_puts_the_running_job_back(store, s3):
    row, _ = store.submit(OWNER_A, KIND_BBOX, BOX)
    gate, stop = threading.Event(), threading.Event()
    stop.set()   # as SIGTERM would, while the job runs
    worker = _worker(store, s3, FakeCompute(gate=gate))
    assert worker.run_one(stop)
    assert worker.abandoned
    back = store.get(row["id"], OWNER_A)
    assert (back["status"], back["attempts"]) == ("queued", 0)
    gate.set()


def test_run_forever_stops_when_asked(store, s3):
    store.submit(OWNER_A, KIND_BBOX, BOX)
    stop = threading.Event()
    worker = _worker(store, s3, FakeCompute(), poll_s=0.05)
    t = threading.Thread(target=worker.run_forever, args=(stop,))
    t.start()
    deadline = time.monotonic() + 5
    while store.list(OWNER_A)[0]["status"] != "done" and time.monotonic() < deadline:
        time.sleep(0.05)
    stop.set()
    t.join(5)
    assert not t.is_alive()
    assert store.list(OWNER_A)[0]["status"] == "done"
