"""Report jobs (#185): submit a report, poll its status, download the result.

    POST /reports        queue a report, with GET /report's parameters as JSON.
                         202 and the new job; or 200 and an existing one, when an
                         identical report is queued, running or recently done
    GET  /reports/{id}   its status, timings and any error; when done, a
                         presigned link to the result in S3
    GET  /reports        the caller's reports, newest first

A report belongs to the API key that submitted it (owner_of: the request's
Principal, rocktalk/api/auth.py). Another key gets a 404 for it. #188 moves
ownership to users.

The worker (rocktalk/api/worker.py), a separate process, claims queued rows,
runs GET /report's code on them, and writes the JSON gzipped to
``s3://$BUCKET_NAME/reports/<id>/result.json.gz``. Results are kept: a
report is something its owner comes back to, and a summary is a few KB.

Identical reports: kind, parameters and data release hash to params_hash.
- Submitting a report the same key already has queued or running returns
  that job.
- A done report, from any key, is reused if it finished within
  REPORT_REUSE_HOURS. The new row points at the same result file, and
  nothing runs. The worker checks again when it claims a job, in case an
  identical one finished in the meantime.
- Until data releases exist (#192), data_release is null, and that window
  is what keeps a reused result from going stale as the pipeline changes
  the data. Once a report names its release, the release decides, and age
  doesn't matter.
Only originals (reused_from null) are reused, so a copy can't extend its
original's window. A failed report is never reused: submitting it again
runs it again.

Rows are read and written with SQLAlchemy Core (report_table, which
migration 024 creates), so the tests run the same code on SQLite. On
Postgres, write transactions start with SET TRANSACTION READ WRITE: the
API's role is read-only by default, and this is the one table it may write.

Kept free of env / DB setup so tests can import it directly; main.py wires it.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from botocore.config import Config as BotoConfig
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from sqlalchemy import (
    JSON, BigInteger, Column, Connection, DateTime, Engine, Index, Integer, MetaData,
    SmallInteger, String, Table, Text, Uuid, insert, select, text, update,
)
from sqlalchemy.dialects import postgresql, sqlite

from .models import Error, Report, ReportJob, ReportJobList, ReportRequest
from .search import bbox_area_km2

KIND_BBOX = "bbox_report"
ACTIVE = ("queued", "running")
RESULTS_PREFIX = "reports"
MAX_ERROR_CHARS = 2000
METRICS = ("files_read", "features_in_bbox", "peak_rss_bytes")
_ACTIVE_SQL = "status IN ('queued', 'running')"

metadata = MetaData()

# Migration 024 (rocktalk/migrations/024_report.sql) creates this table; keep
# the two in step. The tests build it from here on SQLite.
report_table = Table(
    "report", metadata,
    Column("id", Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid.uuid4())),
    Column("api_key_id", Uuid(as_uuid=False), nullable=False),
    Column("kind", Text, nullable=False),
    Column("params", JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
    Column("params_hash", String(64), nullable=False),
    Column("data_release", Text),
    Column("status", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("heartbeat_at", DateTime(timezone=True)),
    Column("attempts", SmallInteger, nullable=False, default=0),
    Column("claim_id", Uuid(as_uuid=False)),
    Column("result_key", Text),
    Column("result_bytes", BigInteger),
    Column("reused_from", Uuid(as_uuid=False)),
    Column("error", Text),
    Column("files_read", Integer),
    Column("features_in_bbox", BigInteger),
    Column("peak_rss_bytes", BigInteger),
    Index("report_owner_created_idx", "api_key_id", "created_at"),
    Index("report_active_uniq", "api_key_id", "params_hash", unique=True,
          postgresql_where=text(_ACTIVE_SQL), sqlite_where=text(_ACTIVE_SQL)),
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def params_hash(kind: str, params: dict, data_release: str | None) -> str:
    """What identical reports share: SHA-256 of kind, params and release."""
    blob = json.dumps({"kind": kind, "params": params, "data_release": data_release},
                      sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def _aware(v: Any) -> Any:
    # SQLite hands timestamps back without their zone; they were UTC.
    return v.replace(tzinfo=timezone.utc) if isinstance(v, datetime) and v.tzinfo is None else v


def _row(r) -> dict | None:
    return None if r is None else {k: _aware(v) for k, v in r._mapping.items()}


def _insert(conn: Connection):
    return {"postgresql": postgresql.insert, "sqlite": sqlite.insert}.get(
        conn.dialect.name, insert)(report_table)


class ReportStore:
    """The report table: what the API and the worker do to it.

    ``clock`` gives every timestamp, so the tests can move time.
    ``reuse_max_age``: how recent a done report must be to be reused while
    data_release is null; zero turns reuse off. A running job whose
    heartbeat is older than ``stale_after`` is queued again by
    :meth:`sweep_stale`, or failed once it has had ``max_attempts``.
    """

    def __init__(self, engine: Engine, *, clock: Callable[[], datetime] = utcnow,
                 reuse_max_age: timedelta = timedelta(hours=24),
                 stale_after: timedelta = timedelta(seconds=120), max_attempts: int = 2):
        self.engine = engine
        self.clock = clock
        self.reuse_max_age = reuse_max_age
        self.stale_after = stale_after
        self.max_attempts = max_attempts

    @contextmanager
    def _write(self) -> Iterator[Connection]:
        with self.engine.begin() as conn:
            if conn.dialect.name == "postgresql":
                conn.execute(text("SET TRANSACTION READ WRITE"))
            yield conn

    def _reusable(self, conn: Connection, h: str, data_release: str | None, now: datetime,
                  not_id: str | None = None) -> dict | None:
        """The newest done original with this hash that may be reused."""
        t = report_table
        q = select(t).where(t.c.params_hash == h, t.c.status == "done",
                            t.c.reused_from.is_(None), t.c.result_key.is_not(None))
        if data_release is None:
            if self.reuse_max_age <= timedelta(0):
                return None
            q = q.where(t.c.finished_at >= now - self.reuse_max_age)
        if not_id is not None:
            q = q.where(t.c.id != not_id)
        return _row(conn.execute(q.order_by(t.c.finished_at.desc()).limit(1)).first())

    def submit(self, owner: str, kind: str, params: dict,
               data_release: str | None = None) -> tuple[dict, bool]:
        """Queue a report for ``owner``, unless an identical one can answer.
        Returns the row, and whether it is a newly queued job."""
        t = report_table
        h = params_hash(kind, params, data_release)
        now = self.clock()
        with self._write() as conn:
            mine = t.c.api_key_id == owner
            active = conn.execute(select(t).where(mine, t.c.params_hash == h,
                                                  t.c.status.in_(ACTIVE))).first()
            if active is not None:
                return _row(active), False

            src = self._reusable(conn, h, data_release, now)
            if src is not None:
                if src["api_key_id"] == owner:
                    return src, False
                copy = conn.execute(select(t).where(mine, t.c.reused_from == src["id"],
                                                    t.c.status == "done")).first()
                if copy is not None:
                    return _row(copy), False
                row = conn.execute(insert(t).values(
                    api_key_id=owner, kind=kind, params=params, params_hash=h,
                    data_release=data_release, status="done", created_at=now,
                    started_at=now, finished_at=now, result_key=src["result_key"],
                    result_bytes=src["result_bytes"], reused_from=src["id"],
                ).returning(*t.c)).first()
                return _row(row), False

            row = conn.execute(_insert(conn).values(
                api_key_id=owner, kind=kind, params=params, params_hash=h,
                data_release=data_release, status="queued", created_at=now,
            ).on_conflict_do_nothing(
                index_elements=["api_key_id", "params_hash"], index_where=text(_ACTIVE_SQL),
            ).returning(*t.c)).first()
            if row is None:  # an identical submit got in first
                row = conn.execute(select(t).where(mine, t.c.params_hash == h,
                                                   t.c.status.in_(ACTIVE))).first()
                return _row(row), False
            return _row(row), True

    def get(self, report_id: str, owner: str) -> dict | None:
        t = report_table
        with self.engine.connect() as conn:
            return _row(conn.execute(select(t).where(t.c.id == report_id,
                                                     t.c.api_key_id == owner)).first())

    def list(self, owner: str, limit: int = 50, offset: int = 0) -> list[dict]:
        t = report_table
        q = (select(t).where(t.c.api_key_id == owner)
             .order_by(t.c.created_at.desc(), t.c.id.desc()).limit(limit).offset(offset))
        with self.engine.connect() as conn:
            return [_row(r) for r in conn.execute(q)]

    # ------------------------------------------------------------- worker side

    def claim(self) -> dict | None:
        """Start the oldest queued job: running, with a fresh claim_id."""
        t = report_table
        now = self.clock()
        oldest = (select(t.c.id).where(t.c.status == "queued")
                  .order_by(t.c.created_at, t.c.id).limit(1)
                  .with_for_update(skip_locked=True).scalar_subquery())
        stmt = (update(t).where(t.c.id == oldest, t.c.status == "queued")
                .values(status="running", started_at=now, heartbeat_at=now, error=None,
                        attempts=t.c.attempts + 1, claim_id=str(uuid.uuid4()))
                .returning(*t.c))
        with self._write() as conn:
            return _row(conn.execute(stmt).first())

    def find_result(self, job: dict) -> dict | None:
        """A done report that can stand in for this claimed job."""
        with self.engine.connect() as conn:
            return self._reusable(conn, job["params_hash"], job["data_release"],
                                  self.clock(), not_id=job["id"])

    def _update_claimed(self, job: dict, **values) -> bool:
        t = report_table
        with self._write() as conn:
            return conn.execute(update(t).where(
                t.c.id == job["id"], t.c.claim_id == job["claim_id"], t.c.status == "running",
            ).values(**values)).rowcount == 1

    def heartbeat(self, job: dict) -> bool:
        """False once the claim is lost (swept, or released)."""
        return self._update_claimed(job, heartbeat_at=self.clock())

    def finish(self, job: dict, result_key: str, result_bytes: int, *,
               reused_from: str | None = None, metrics: dict | None = None) -> bool:
        return self._update_claimed(
            job, status="done", finished_at=self.clock(), result_key=result_key,
            result_bytes=result_bytes, reused_from=reused_from, error=None,
            **{k: v for k, v in (metrics or {}).items() if k in METRICS})

    def fail(self, job: dict, error: str, metrics: dict | None = None) -> bool:
        return self._update_claimed(
            job, status="failed", finished_at=self.clock(), error=error[:MAX_ERROR_CHARS],
            **{k: v for k, v in (metrics or {}).items() if k in METRICS})

    def release(self, job: dict) -> bool:
        """Back to the queue without counting the attempt (the worker is
        stopping, not failing)."""
        t = report_table
        return self._update_claimed(job, status="queued", started_at=None, heartbeat_at=None,
                                    claim_id=None, attempts=t.c.attempts - 1)

    def sweep_stale(self) -> tuple[int, int]:
        """Running jobs whose worker went quiet: queue them again, or fail
        them after max_attempts. Returns (requeued, failed)."""
        t = report_table
        now = self.clock()
        stale = (t.c.status == "running", t.c.heartbeat_at < now - self.stale_after)
        with self._write() as conn:
            failed = conn.execute(update(t).where(*stale, t.c.attempts >= self.max_attempts).values(
                status="failed", finished_at=now, claim_id=None,
                error=f"the worker stopped without finishing it, {self.max_attempts} times; "
                      "it may need more memory than the worker has",
            )).rowcount
            requeued = conn.execute(update(t).where(*stale, t.c.attempts < self.max_attempts)
                                    .values(status="queued", started_at=None,
                                            heartbeat_at=None, claim_id=None)).rowcount
        return requeued, failed


# ------------------------------------------------------------------ results

def s3_client(session, region: str):
    """An S3 client for report results, from a boto3 session. It signs with
    SigV4 explicitly: botocore still presigns S3 URLs with the legacy SigV2
    unless told otherwise, and S3 has deprecated SigV2 (newer buckets refuse
    it)."""
    return session.client("s3", region_name=region,
                          config=BotoConfig(signature_version="s3v4"))


class S3Results:
    """Report result files in the bucket, and presigned links to them."""

    def __init__(self, client, bucket: str, *, prefix: str = RESULTS_PREFIX,
                 url_expires_s: int = 900, clock: Callable[[], datetime] = utcnow):
        self.client = client
        self.bucket = bucket
        self.prefix = prefix
        self.url_expires_s = url_expires_s
        self.clock = clock

    def key_for(self, report_id: str) -> str:
        return f"{self.prefix}/{report_id}/result.json.gz"

    def put(self, report_id: str, body: bytes) -> tuple[str, int]:
        """Store the JSON gzipped, served with Content-Encoding: gzip so
        browsers and HTTP clients unpack it. Returns (key, gzipped size)."""
        key = self.key_for(report_id)
        data = gzip.compress(body, mtime=0)
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data,
                               ContentType="application/json", ContentEncoding="gzip")
        return key, len(data)

    def url(self, key: str) -> tuple[str, datetime]:
        """A presigned GET for the key, and when it expires. Signed with the
        instance role's temporary credentials, so it can lapse sooner if
        those do."""
        expires = self.clock() + timedelta(seconds=self.url_expires_s)
        url = self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=self.url_expires_s)
        return url, expires


def serialize_report(out: dict) -> bytes:
    """The JSON GET /report sends for ``out``: checked against Report, with
    unset fields (``features`` without geometry) left out."""
    return Report.model_validate(out).model_dump_json(exclude_unset=True).encode()


def error_text(e: BaseException) -> str:
    first = (str(e).strip().splitlines() or [""])[0]
    return f"{type(e).__name__}: {first}"[:MAX_ERROR_CHARS] if first else type(e).__name__


def sync_limit_message(n_files: int, limit: int) -> str:
    """GET /report's 400 for a box over too many maps to answer inline."""
    return (f"{n_files:,} maps overlap this bbox; /report answers inline for up to "
            f"{limit:,}. Submit it as a report job instead: POST /reports with the same "
            f"parameters as JSON, then poll GET /reports/{{id}} until it is done and "
            f"download the result from its download_url.")


# ------------------------------------------------------------------- the API

@dataclass(frozen=True)
class ReportLimits:
    # Memory, not response size, is what limits a job's geometry: the worker
    # builds the whole feature list as /report does. 0 = no cap.
    geometry_max_area_km2: float = 1000


def check_request(p: ReportRequest, limits: ReportLimits) -> None:
    if not (p.minx < p.maxx and p.miny < p.maxy):
        raise HTTPException(400, "invalid bbox")
    cap = limits.geometry_max_area_km2
    if p.geometry and cap > 0:
        area = bbox_area_km2(p.minx, p.miny, p.maxx, p.maxy)
        if area > cap:
            raise HTTPException(400, f"bbox covers {area:,.0f} km²; a report with geometry=true "
                                     f"accepts up to {cap:,.0f} km². Draw a smaller box, or "
                                     f"leave geometry out.")


def job_view(row: dict, results: S3Results) -> dict:
    """A report row as ReportJob: timings, and a fresh link when done."""
    created, started, finished = row["created_at"], row["started_at"], row["finished_at"]
    url = expires = None
    if row["status"] == "done" and row["result_key"]:
        url, expires = results.url(row["result_key"])
    return {
        "id": row["id"], "kind": row["kind"], "status": row["status"],
        "params": row["params"], "data_release": row["data_release"],
        "created_at": created, "started_at": started, "finished_at": finished,
        "queue_seconds": round((started - created).total_seconds(), 3) if started else None,
        "run_seconds": (round((finished - started).total_seconds(), 3)
                        if started and finished else None),
        "attempts": row["attempts"], "error": row["error"],
        "result_bytes": row["result_bytes"],
        "download_url": url, "download_expires_at": expires,
    }


def owner_of(request: Request) -> str:
    """Who a report belongs to: the API key that sent the request. (#188:
    the user, when the request has one.)"""
    return request.state.principal.api_key_id


# main.py includes this in its API-key-protected router; the app's state
# holds the ReportStore (reports), S3Results (report_results) and
# ReportLimits (report_limits).
router = APIRouter(tags=["reports"])
NOT_FOUND = {404: {"model": Error, "description": "No such report, or another key's"}}


@router.post(
    "/reports", status_code=202, response_model=ReportJob, summary="Submit a report job",
    responses={
        200: {"model": ReportJob, "description": "An identical report is already queued, "
                                                 "running or done: that one"},
        400: {"model": Error, "description": "Invalid bounding box, or one larger than "
                                             "the area cap for geometry"},
    },
)
def submit_report(body: ReportRequest, request: Request, response: Response):
    """Queue what `GET /report` would answer for these parameters. Use it
    for boxes `/report` won't answer inline, or to keep the result.

    Poll `GET /reports/{id}` (the `Location` header) until `status` is
    `done` or `failed`; a done report has a `download_url`. Submitting a
    report you already have queued or running returns that job, and one
    that finished recently is reused instead of run again; both answer 200."""
    check_request(body, request.app.state.report_limits)
    row, created = request.app.state.reports.submit(owner_of(request), KIND_BBOX,
                                                    body.model_dump())
    response.status_code = 202 if created else 200
    response.headers["Location"] = str(request.url_for("get_report", report_id=row["id"]))
    return job_view(row, request.app.state.report_results)


@router.get(
    "/reports/{report_id}", response_model=ReportJob, summary="A report job's status",
    responses=NOT_FOUND,
)
def get_report(
    request: Request,
    report_id: str = PathParam(..., description="The `id` from `POST /reports`",
                               json_schema_extra={"format": "uuid"}),
):
    """Its status, timings and any error, and once it's done, a presigned
    link to download the result. The link expires within minutes; ask again
    for a new one."""
    try:
        uuid.UUID(report_id)
    except ValueError:
        raise HTTPException(404, "report not found") from None
    row = request.app.state.reports.get(report_id, owner_of(request))
    if row is None:
        raise HTTPException(404, "report not found")
    return job_view(row, request.app.state.report_results)


@router.get("/reports", response_model=ReportJobList, summary="Your report jobs")
def list_reports(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """The reports this API key has submitted, newest first, with download
    links for the done ones."""
    rows = request.app.state.reports.list(owner_of(request), limit, offset)
    results = request.app.state.report_results
    return {"limit": limit, "offset": offset, "reports": [job_view(r, results) for r in rows]}
