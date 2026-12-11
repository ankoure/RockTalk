"""Report jobs (#185): the report table (rocktalk/api/report_store.py) and the
/reports endpoints (rocktalk/api/reports.py).

The store runs on SQLite here, from report_store.report_table. Set
ROCKTALK_TEST_PG_URL to a scratch Postgres (a superuser on a throwaway
database, e.g. the postgis/postgis Docker image) to run the same tests on
Postgres, against migrations 016, 022, 024 and 034, in a schema of their own
that is dropped afterwards.

main.py can't be imported here, so the HTTP tests wire the router into a
small app the way main.py does, with require_principal and current_release
replaced by fakes. The Lambda side (marking rows as the job runs) is in
tests/test_report_jobs.py.
"""

import gzip
import io
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from api.auth import Principal, require_principal
from api.releases import LIVE, Release
from api.report_job import Caps
from api.report_store import Owner, ReportStore, metadata, metrics_columns, params_hash
from api.reports import ReportQueue, S3Results, job_message, make_router, s3_client

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "rocktalk" / "migrations"

KEY_A = "5d6f2a40-1b0e-4a8e-9a43-0c2d3a1b0a0a"
KEY_B = "8c1e7d52-3f4b-4c6d-8e9f-1a2b3c4d5e6f"
USER = "0b1c2d3e-4f50-4617-8293-a4b5c6d7e8f9"
A, B = Owner(KEY_A, api_key_id=KEY_A), Owner(KEY_B, api_key_id=KEY_B)
U = Owner(USER, user_id=USER, api_key_id=KEY_B)  # a key that belongs to a user
REL = "20261122-153000"

BOX = {
    "minx": -111.95,
    "miny": 33.40,
    "maxx": -111.85,
    "maxy": 33.49,
    "classification": None,
    "geometry": False,
}
OTHER_BOX = {**BOX, "maxx": -111.80}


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
        for m in (
            "016_api_key.sql",
            "022_app_user.sql",
            "024_report.sql",
            "034_report_outputs.sql",
        ):
            c.exec_driver_sql((MIGRATIONS / m).read_text())
        c.execute(
            text(
                "INSERT INTO app_user (id, idp_issuer, idp_subject) "
                "VALUES (CAST(:id AS uuid), 'https://idp', 'sub')"
            ),
            {"id": USER},
        )
        for key in (KEY_A, KEY_B):
            c.execute(
                text(
                    "INSERT INTO api_key (id, name, key_prefix, key_hash) "
                    "VALUES (CAST(:id AS uuid), 'test', 'rt_test', :h)"
                ),
                {"id": key, "h": key.replace("-", "").ljust(64, "0")},
            )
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
    return ReportStore(
        engine,
        clock=clock,
        reuse_max_age=timedelta(hours=24),
        give_up_after=timedelta(hours=1),
    )


def _done(store, owner=A, params=BOX, release=None, key="reports/x/result.json.gz"):
    """Submit a report and finish it as the worker would; the finished row."""
    row, created = store.submit(owner, "report", params, release)
    assert created
    assert store.mark_running(row["id"], 1)
    assert store.mark_done(
        row["id"], key, 123, {"files": 4, "features": 9, "peak_rss_mb": 2}
    )
    return store.get(row["id"], owner.id)


# ------------------------------------------------------------------- owners


def test_owner_is_the_user_else_the_key():
    assert Owner.of(Principal(user_id=USER, api_key_id=KEY_B)) == U
    assert Owner.of(Principal(user_id=USER)) == Owner(USER, user_id=USER)
    assert Owner.of(Principal(api_key_id=KEY_A)) == A
    with pytest.raises(ValueError):
        Owner.of(Principal())


def test_params_hash_identifies_identical_reports():
    assert params_hash("report", BOX, None) == params_hash(
        "report", dict(reversed(BOX.items())), None
    )
    assert params_hash("report", BOX, None) != params_hash("report", OTHER_BOX, None)
    assert params_hash("report", BOX, None) != params_hash("report", BOX, REL)


def test_metrics_columns():
    assert metrics_columns({"files": 3, "features": 10, "peak_rss_mb": 1.5}) == {
        "files_read": 3,
        "features_in_bbox": 10,
        "peak_rss_bytes": 1572864,
    }
    assert metrics_columns(None) == {
        "files_read": None,
        "features_in_bbox": None,
        "peak_rss_bytes": None,
    }


# ------------------------------------------------------------------- submit


def test_submit_queues_a_job(store, clock):
    row, created = store.submit(U, "report", BOX, REL)
    assert created and row["status"] == "queued" and row["attempts"] == 0
    assert (row["owner_id"], row["user_id"], row["api_key_id"]) == (USER, USER, KEY_B)
    assert row["data_release"] == REL and row["created_at"] == clock()
    assert row["params"] == BOX


def test_identical_submit_returns_the_job_in_flight(store):
    first, _ = store.submit(A, "report", BOX, REL)
    again, created = store.submit(A, "report", BOX, REL)
    assert not created and again["id"] == first["id"]
    store.mark_running(first["id"], 1)
    again, created = store.submit(A, "report", BOX, REL)
    assert not created and again["id"] == first["id"]


def test_another_owners_job_in_flight_is_not_shared(store):
    first, _ = store.submit(A, "report", BOX, REL)
    other, created = store.submit(B, "report", BOX, REL)
    assert created and other["id"] != first["id"]


def test_a_done_report_is_reused(store):
    src = _done(store, A, release=REL)
    mine, created = store.submit(A, "report", BOX, REL)
    assert not created and mine["id"] == src["id"]
    copy, created = store.submit(B, "report", BOX, REL)
    assert not created and copy["status"] == "done" and copy["reused_from"] == src["id"]
    assert copy["result_key"] == src["result_key"] and copy["owner_id"] == KEY_B
    again, _ = store.submit(B, "report", BOX, REL)
    assert again["id"] == copy["id"]


def test_a_release_is_reused_at_any_age(store, clock):
    src = _done(store, A, release=REL)
    clock.advance(days=30)
    copy, created = store.submit(B, "report", BOX, REL)
    assert not created and copy["reused_from"] == src["id"]


FILES = {
    "files": [
        {
            "format": "gpkg",
            "name": "geology.gpkg",
            "key": "reports/x/geology.gpkg",
            "content_type": "application/geopackage+sqlite3",
            "bytes": 2048,
        }
    ],
    "withheld": ["d9"],
    "features": 11,
    "seconds": 1.5,
}


def test_a_reused_report_has_the_originals_files(store):
    """#187: files are part of the parameters, so a copy points at the
    original's."""
    params = {**BOX, "formats": ["gpkg"]}
    row, _ = store.submit(A, "report", params, REL)
    store.mark_running(row["id"], 1)
    store.mark_done(row["id"], "reports/x/result.json.gz", 123, None, FILES)
    assert store.get(row["id"], KEY_A)["outputs"] == FILES
    copy, created = store.submit(B, "report", params, REL)
    assert not created and copy["reused_from"] == row["id"]
    assert copy["outputs"] == FILES
    # The same box without files is another report.
    _, created = store.submit(B, "report", BOX, REL)
    assert created


def test_a_report_without_files_has_no_outputs(store):
    assert _done(store, A, release=REL)["outputs"] is None


def test_another_release_runs_again(store):
    _done(store, A, release=REL)
    row, created = store.submit(A, "report", BOX, "20261201-090000")
    assert created and row["status"] == "queued"


def test_live_tables_are_reused_within_the_window(store, clock):
    src = _done(store, A, release=None)
    clock.advance(hours=23)
    copy, created = store.submit(B, "report", BOX, None)
    assert not created and copy["reused_from"] == src["id"]
    clock.advance(hours=2)
    row, created = store.submit(A, "report", BOX, None)
    assert created and row["status"] == "queued"


def test_reuse_of_live_tables_can_be_turned_off(engine, clock):
    store = ReportStore(engine, clock=clock, reuse_max_age=timedelta(0))
    _done(store, A)
    _, created = store.submit(B, "report", BOX, None)
    assert created


def test_a_failed_report_runs_again(store):
    row, _ = store.submit(A, "report", BOX, REL)
    store.mark_failed(row["id"], "boom")
    again, created = store.submit(A, "report", BOX, REL)
    assert created and again["id"] != row["id"]


# ------------------------------------------------------------ the worker's


def test_lifecycle(store, clock):
    row, _ = store.submit(A, "report", BOX, REL)
    clock.advance(seconds=2)
    store.mark_running(row["id"], 1)
    clock.advance(seconds=5)
    store.mark_retrying(row["id"], 1, "attempt 1 of 2: ConnectionError: db down")
    got = store.get(row["id"], KEY_A)
    assert (
        got["status"] == "queued" and got["attempts"] == 1 and "db down" in got["error"]
    )
    store.mark_running(row["id"], 2)
    clock.advance(seconds=3)
    assert store.record(
        {
            "id": row["id"],
            "status": "done",
            "result_key": "reports/k",
            "result_bytes": 50,
            "metrics": {"files": 2, "features": 5},
        }
    )
    got = store.get(row["id"], KEY_A)
    assert (got["status"], got["attempts"], got["error"]) == ("done", 2, None)
    assert got["finished_at"] - got["started_at"] == timedelta(seconds=3)
    assert (got["files_read"], got["features_in_bbox"]) == (2, 5)


def test_record_a_failure(store):
    row, _ = store.submit(A, "report", BOX, REL)
    store.record(
        {"id": row["id"], "status": "failed", "error": "invalid bbox", "metrics": None}
    )
    got = store.get(row["id"], KEY_A)
    assert got["status"] == "failed" and got["error"] == "invalid bbox"


def test_marking_a_job_without_a_row(store):
    assert not store.mark_running(str(uuid.uuid4()), 1)


def test_a_job_never_finished_is_given_up(store, clock):
    stuck, _ = store.submit(A, "report", BOX, REL)
    store.mark_running(stuck["id"], 2)
    fresh, _ = store.submit(A, "report", OTHER_BOX, REL)
    clock.advance(minutes=59)
    assert store.get(stuck["id"], KEY_A)["status"] == "running"
    clock.advance(minutes=2)
    store.submit(A, "report", {**BOX, "geometry": True}, REL)
    got = store.get(stuck["id"], KEY_A)
    assert got["status"] == "failed" and "stopped without finishing" in got["error"]
    listed = {r["id"]: r["status"] for r in store.list(KEY_A)}
    assert listed[fresh["id"]] == "failed" and len(listed) == 3
    # Done jobs are left alone, and a new submit of the same box runs again.
    _, created = store.submit(A, "report", BOX, REL)
    assert created


# ---------------------------------------------------------- get and list


def test_reports_are_visible_to_their_owner_only(store, clock):
    a1, _ = store.submit(A, "report", BOX, REL)
    clock.advance(seconds=1)
    a2, _ = store.submit(A, "report", OTHER_BOX, REL)
    b1, _ = store.submit(B, "report", BOX, REL)
    assert store.get(a1["id"], KEY_A)["id"] == a1["id"]
    assert store.get(a1["id"], KEY_B) is None
    assert [r["id"] for r in store.list(KEY_A)] == [a2["id"], a1["id"]]
    assert [r["id"] for r in store.list(KEY_A, limit=1, offset=1)] == [a1["id"]]
    assert [r["id"] for r in store.list(KEY_B)] == [b1["id"]]


# ------------------------------------------------------------------ results


class FakeS3:
    def __init__(self):
        self.signed = []
        self.objects = {}  # key -> bytes, as stored (gzipped)

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.signed.append((op, Params, ExpiresIn))
        return f"https://s3.example/{Params['Key']}?sig=x"

    def get_object(self, Bucket, Key):
        from botocore.response import StreamingBody

        if Key not in self.objects:
            raise ConnectionError("S3 unreachable")
        data = self.objects[Key]
        return {"Body": StreamingBody(io.BytesIO(data), len(data))}


class FakeSQS:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send_message(self, QueueUrl, MessageBody):
        if self.fail:
            raise ConnectionError("SQS unreachable")
        self.sent.append((QueueUrl, MessageBody))


def test_presigned_links(clock):
    s3 = FakeS3()
    url, expires = S3Results(s3, "b", url_expires_s=600, clock=clock).url("reports/k")
    assert (
        url == "https://s3.example/reports/k?sig=x"
        and expires == clock() + timedelta(seconds=600)
    )
    assert s3.signed == [("get_object", {"Bucket": "b", "Key": "reports/k"}, 600)]


def test_presigned_links_can_name_the_download(clock):
    s3 = FakeS3()
    S3Results(s3, "b", clock=clock).url("reports/k", "rocktalk-report-k.json")
    ((_, params, _),) = s3.signed
    assert (
        params["ResponseContentDisposition"]
        == 'attachment; filename="rocktalk-report-k.json"'
    )


def test_presigned_links_are_sigv4():
    import boto3

    client = s3_client(
        boto3.Session(aws_access_key_id="AKIAEXAMPLE", aws_secret_access_key="secret"),
        "us-east-1",
    )
    url = client.generate_presigned_url(
        "get_object", Params={"Bucket": "b", "Key": "k"}, ExpiresIn=60
    )
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url


def test_job_message_names_its_release():
    row = {"id": "i", "kind": "report", "params": BOX, "data_release": REL}
    assert job_message(row) == {
        "id": "i",
        "kind": "report",
        "params": BOX,
        "release": REL,
    }


# --------------------------------------------------------------------- HTTP


def fake_principal(
    x_test_user: str | None = Header(None), x_test_key: str | None = Header(None)
):
    if not (x_test_user or x_test_key):
        raise HTTPException(401, "missing credentials")
    return Principal(user_id=x_test_user, api_key_id=x_test_key)


class Served:
    release = Release(REL, "release_20261122_153000", f"tiles/{REL}/features.pmtiles")


def fake_release():
    return Served.release


@pytest.fixture
def sqs():
    return FakeSQS()


@pytest.fixture
def client(store, sqs, clock):
    app = FastAPI()
    app.state.reports = store
    app.state.report_results = S3Results(FakeS3(), "b", clock=clock)
    app.state.report_queue = ReportQueue(sqs, "https://sqs/queue")
    app.state.report_caps = Caps()
    app.include_router(make_router(fake_release), prefix="/api")
    app.dependency_overrides[require_principal] = fake_principal
    Served.release = Release(
        REL, "release_20261122_153000", f"tiles/{REL}/features.pmtiles"
    )
    return TestClient(app)


KA = {"X-Test-Key": KEY_A}
KB = {"X-Test-Key": KEY_B}
UB = {"X-Test-User": USER, "X-Test-Key": KEY_B}
BODY = {k: v for k, v in BOX.items() if v is not None}


def test_post_queues_and_points_to_the_job(client, sqs):
    r = client.post("/api/reports", json=BODY, headers=KA)
    assert r.status_code == 202, r.text
    job = r.json()
    assert (
        job["status"] == "queued" and job["kind"] == "report" and job["release"] == REL
    )
    assert r.headers["location"].endswith(f"/api/reports/{job['id']}")
    ((url, body),) = sqs.sent
    assert url == "https://sqs/queue"
    assert json.loads(body) == {
        "id": job["id"],
        "kind": "report",
        "params": BOX,
        "release": REL,
    }
    again = client.post("/api/reports", json=BODY, headers=KA)
    assert again.status_code == 200 and again.json()["id"] == job["id"]
    assert len(sqs.sent) == 1  # not queued twice


def test_post_before_any_release_reads_the_pipelines_tables(client, sqs):
    Served.release = LIVE
    r = client.post("/api/reports", json=BODY, headers=KA)
    assert r.status_code == 202 and r.json()["release"] is None
    assert '"release": null' in sqs.sent[0][1]


@pytest.mark.parametrize(
    "body, status",
    [
        ({**BODY, "minx": -111.80}, 400),  # west of east
        ({**BODY, "minx": -200}, 422),
        ({**BODY, "colour": "red"}, 422),
        ({"minx": -125, "miny": 25, "maxx": -66, "maxy": 49, "geometry": True}, 400),
        ({**BODY, "formats": ["pdf"]}, 422),
        ({"minx": -125, "miny": 25, "maxx": -66, "maxy": 49, "formats": ["gpkg"]}, 400),
    ],
)
def test_post_rejects_bad_parameters(client, sqs, body, status):
    r = client.post("/api/reports", json=body, headers=KA)
    assert r.status_code == status, r.text
    assert sqs.sent == []


def test_post_with_files_queues_them_in_order(client, sqs):
    """#187: formats reach the worker ordered and once each; without any,
    the message is what it was before files existed."""
    body = {**BODY, "formats": ["summary", "gpkg", "summary"]}
    r = client.post("/api/reports", json=body, headers=KA)
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["params"]["formats"] == ["gpkg", "summary"]
    assert json.loads(sqs.sent[0][1])["params"] == {
        **BOX,
        "formats": ["gpkg", "summary"],
    }
    # The same files asked for in another order: the same report.
    again = client.post(
        "/api/reports", json={**BODY, "formats": ["gpkg", "summary"]}, headers=KA
    )
    assert again.status_code == 200 and again.json()["id"] == job["id"]
    # No files: another report, with the old message.
    plain = client.post("/api/reports", json=BODY, headers=KA)
    assert plain.status_code == 202 and plain.json()["params"]["formats"] == []
    assert "formats" not in json.loads(sqs.sent[1][1])["params"]


def test_files_over_the_geometry_cap_say_so(client):
    body = {"minx": -125, "miny": 25, "maxx": -66, "maxy": 49, "formats": ["summary"]}
    r = client.post("/api/reports", json=body, headers=KA)
    assert r.status_code == 400 and "with files (formats)" in r.json()["detail"]


def test_done_report_links_each_file(client, store):
    job = client.post(
        "/api/reports", json={**BODY, "formats": ["gpkg", "summary"]}, headers=KA
    ).json()
    assert client.get(f"/api/reports/{job['id']}", headers=KA).json()["files"] == []
    store.mark_running(job["id"], 1)
    outputs = {
        "files": [
            {
                "format": fmt,
                "name": name,
                "key": f"reports/{job['id']}/{name}",
                "content_type": ctype,
                "bytes": n,
            }
            for fmt, name, ctype, n in (
                ("gpkg", "geology.gpkg", "application/geopackage+sqlite3", 4096),
                ("summary", "summary.html", "text/html; charset=utf-8", 900),
                ("summary", "summary.json", "application/json", 300),
            )
        ],
        "withheld": ["d9"],
        "features": 11,
        "seconds": 2.0,
    }
    store.mark_done(
        job["id"], f"reports/{job['id']}/result.json.gz", 321, None, outputs
    )
    got = client.get(f"/api/reports/{job['id']}", headers=KA).json()
    assert [(f["format"], f["name"], f["bytes"]) for f in got["files"]] == [
        ("gpkg", "geology.gpkg", 4096),
        ("summary", "summary.html", 900),
        ("summary", "summary.json", 300),
    ]
    assert got["files"][0]["download_url"] == (
        f"https://s3.example/reports/{job['id']}/geology.gpkg?sig=x"
    )
    assert got["files"][0]["content_type"] == "application/geopackage+sqlite3"
    assert "key" not in got["files"][0]
    assert got["withheld_datasets"] == ["d9"]
    signed = {
        p["Key"]: p["ResponseContentDisposition"]
        for _, p, _ in client.app.state.report_results.client.signed
    }
    prefix = f"rocktalk-report-{job['id']}"
    assert signed[f"reports/{job['id']}/geology.gpkg"] == (
        f'attachment; filename="{prefix}-geology.gpkg"'
    )
    assert signed[f"reports/{job['id']}/summary.html"] == (
        f'inline; filename="{prefix}-summary.html"'
    )
    listed = client.get("/api/reports", headers=KA).json()["reports"]
    assert len(listed[0]["files"]) == 3


def test_post_accepts_a_continent_sized_summary(client):
    body = {"minx": -125, "miny": 25, "maxx": -66, "maxy": 49}
    assert client.post("/api/reports", json=body, headers=KA).status_code == 202


def test_post_without_a_queue_is_503(client, store):
    client.app.state.report_queue = None
    r = client.post("/api/reports", json=BODY, headers=KA)
    assert r.status_code == 503 and "REPORT_QUEUE_URL" in r.json()["detail"]
    assert store.list(KEY_A) == []


def test_post_when_the_queue_fails(client, store):
    client.app.state.report_queue = ReportQueue(FakeSQS(fail=True), "https://sqs/queue")
    r = client.post("/api/reports", json=BODY, headers=KA)
    assert r.status_code == 503
    (row,) = store.list(KEY_A)
    assert row["status"] == "failed" and "couldn't queue" in row["error"]
    client.app.state.report_queue = ReportQueue(FakeSQS(), "https://sqs/queue")
    assert client.post("/api/reports", json=BODY, headers=KA).status_code == 202


def test_reports_need_credentials(client):
    assert client.post("/api/reports", json=BODY).status_code == 401
    assert client.get("/api/reports").status_code == 401


def test_one_owner_cant_read_anothers_report(client):
    job = client.post("/api/reports", json=BODY, headers=KA).json()
    assert client.get(f"/api/reports/{job['id']}", headers=KA).status_code == 200
    assert client.get(f"/api/reports/{job['id']}", headers=KB).status_code == 404
    assert client.get("/api/reports/not-a-uuid", headers=KA).status_code == 404


def test_a_users_reports_follow_the_user(client):
    """A key that belongs to a user files reports under the user, so the user's
    login token sees them; the key alone, without its user, doesn't."""
    job = client.post("/api/reports", json=BODY, headers=UB).json()
    assert (
        client.get(
            f"/api/reports/{job['id']}", headers={"X-Test-User": USER}
        ).status_code
        == 200
    )
    assert client.get(f"/api/reports/{job['id']}", headers=KB).status_code == 404


def test_list_is_newest_first(client, clock):
    first = client.post("/api/reports", json=BODY, headers=KA).json()
    clock.advance(seconds=1)
    second = client.post(
        "/api/reports", json={**BODY, "maxx": -111.80}, headers=KA
    ).json()
    r = client.get("/api/reports", headers=KA)
    assert [j["id"] for j in r.json()["reports"]] == [second["id"], first["id"]]
    assert client.get("/api/reports?limit=1", headers=KA).json()["limit"] == 1


def test_done_report_has_a_download_link(client, store, clock):
    job = client.post("/api/reports", json=BODY, headers=KA).json()
    assert (
        client.get(f"/api/reports/{job['id']}", headers=KA).json()["download_url"]
        is None
    )
    clock.advance(seconds=3)
    store.mark_running(job["id"], 1)
    clock.advance(seconds=4)
    store.mark_done(job["id"], f"reports/{job['id']}/result.json.gz", 321)
    got = client.get(f"/api/reports/{job['id']}", headers=KA).json()
    assert got["status"] == "done" and got["result_bytes"] == 321
    assert (
        got["download_url"]
        == f"https://s3.example/reports/{job['id']}/result.json.gz?sig=x"
    )
    assert (got["queue_seconds"], got["run_seconds"]) == (3.0, 4.0)
    ((_, params, _),) = client.app.state.report_results.client.signed
    assert params["ResponseContentDisposition"] == (
        f'attachment; filename="rocktalk-report-{job["id"]}.json"'
    )


def test_failed_report_shows_its_error(client, store):
    job = client.post("/api/reports", json=BODY, headers=KA).json()
    store.mark_failed(job["id"], "data release 20261122-153000 no longer exists")
    got = client.get(f"/api/reports/{job['id']}", headers=KA).json()
    assert got["status"] == "failed" and "no longer exists" in got["error"]
    assert got["download_url"] is None


RESULT = {
    "bbox": [BOX["minx"], BOX["miny"], BOX["maxx"], BOX["maxy"]],
    "geometry": False,
    "datasets": [],
    "release": REL,
}


def _finish(client, store, job, result=RESULT):
    """Finish a job as the worker does: the gzipped result in S3, the row done."""
    key = f"reports/{job['id']}/result.json.gz"
    data = gzip.compress(json.dumps(result).encode())
    client.app.state.report_results.client.objects[key] = data
    store.mark_running(job["id"], 1)
    store.mark_done(job["id"], key, len(data))


def test_result_is_relayed_gzipped(client, store):
    job = client.post("/api/reports", json=BODY, headers=KA).json()
    _finish(client, store, job)
    r = client.get(f"/api/reports/{job['id']}/result", headers=KA)
    assert r.status_code == 200, r.text
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["content-type"] == "application/json"
    assert "private" in r.headers["cache-control"]
    assert r.json() == RESULT  # httpx undoes the gzip, as a browser does


def test_result_before_its_done_is_409(client, store):
    job = client.post("/api/reports", json=BODY, headers=KA).json()
    r = client.get(f"/api/reports/{job['id']}/result", headers=KA)
    assert r.status_code == 409 and "queued" in r.json()["detail"]
    store.mark_failed(job["id"], "boom")
    assert client.get(f"/api/reports/{job['id']}/result", headers=KA).status_code == 409


def test_result_is_the_owners_only(client, store):
    job = client.post("/api/reports", json=BODY, headers=KA).json()
    _finish(client, store, job)
    assert client.get(f"/api/reports/{job['id']}/result", headers=KB).status_code == 404
    assert client.get(f"/api/reports/{job['id']}/result").status_code == 401
    assert client.get("/api/reports/not-a-uuid/result", headers=KA).status_code == 404


def test_result_missing_from_s3_is_502(client, store):
    job = client.post("/api/reports", json=BODY, headers=KA).json()
    store.mark_running(job["id"], 1)
    store.mark_done(job["id"], f"reports/{job['id']}/result.json.gz", 10)
    r = client.get(f"/api/reports/{job['id']}/result", headers=KA)
    assert r.status_code == 502 and "try again" in r.json()["detail"]
