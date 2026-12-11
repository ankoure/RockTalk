"""The ``report`` table (#185): report jobs, who owns them, and how they went.

The API writes a row when a report is submitted (POST /reports,
rocktalk/api/reports.py) and reads it back for GET /reports. The Lambda
worker (lambda_worker.py, #186) updates it as it runs the job: running, then
done or failed (``mark_*``). Migration 024 creates the table and 034 adds
``outputs``; keep ``report_table`` in step with them. The tests build it
from here on SQLite.

Owner: the user, when the request has one (a login token, or an API key that
belongs to a user); otherwise the API key (``Owner.of``). ``owner_id`` is
that id, and the other owner's reports are invisible to it.

Identical reports: kind, parameters and data release hash to params_hash.
- Submitting a report the same owner has queued or running returns that job.
- A done report, from any owner, is reused for the same hash: at any age
  when it names a data release, which never changes; within
  ``reuse_max_age`` when it doesn't (the pipeline's live tables, before any
  release is published). The new row points at the same result file, and
  nothing runs.
Only originals (reused_from null) are reused, so a copy can't extend its
original's window. A failed report is never reused: submitting it again
runs it again. The files a report's ``formats`` asked for (#187) are part of
its parameters, so a reused report has the same ones: the copy points at
them too (``outputs``).

A job the worker never finished (killed every time it tried, so its message
went to the dead-letter queue) stays queued or running. Reading it after
``give_up_after`` marks it failed.

Writes open their transactions with SET TRANSACTION READ WRITE on Postgres:
the API's and the worker's role, rocktalk_api, is read-only by default, and
this is the one table it may update.

Imports only SQLAlchemy, so the worker's image (no FastAPI) can use it.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    Connection,
    DateTime,
    Engine,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    Table,
    Text,
    Uuid,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.dialects import postgresql, sqlite

KIND_REPORT = "report"  # = report_job.KIND_REPORT
ACTIVE = ("queued", "running")
MAX_ERROR_CHARS = 2000
_ACTIVE_SQL = "status IN ('queued', 'running')"

metadata = MetaData()

# Migration 024 (rocktalk/migrations/024_report.sql) creates this table, and
# 034_report_outputs.sql adds `outputs`; keep them in step.
report_table = Table(
    "report",
    metadata,
    Column(
        "id", Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid.uuid4())
    ),
    Column("owner_id", Uuid(as_uuid=False), nullable=False),
    Column("user_id", Uuid(as_uuid=False)),
    Column("api_key_id", Uuid(as_uuid=False)),
    Column("kind", Text, nullable=False),
    Column(
        "params", JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False
    ),
    Column("params_hash", String(64), nullable=False),
    Column("data_release", Text),
    Column("status", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("attempts", SmallInteger, nullable=False, default=0),
    Column("result_key", Text),
    Column("result_bytes", BigInteger),
    # The files params.formats asked for (#187, migration 034): report_job's
    # status "outputs", {files: [{format, name, key, content_type, bytes}],
    # withheld: [dataset ids], ...}. Null without formats.
    Column(
        "outputs",
        JSON(none_as_null=True).with_variant(
            postgresql.JSONB(none_as_null=True), "postgresql"
        ),
    ),
    Column("reused_from", Uuid(as_uuid=False)),
    Column("error", Text),
    Column("files_read", Integer),
    Column("features_in_bbox", BigInteger),
    Column("peak_rss_bytes", BigInteger),
    Index("report_owner_created_idx", "owner_id", "created_at"),
    Index(
        "report_active_uniq",
        "owner_id",
        "params_hash",
        unique=True,
        postgresql_where=text(_ACTIVE_SQL),
        sqlite_where=text(_ACTIVE_SQL),
    ),
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Owner:
    """Who a report belongs to, and who submitted it."""

    id: str  # owner_id: the user's id, else the key's
    user_id: str | None = None
    api_key_id: str | None = None

    @classmethod
    def of(cls, principal: Any) -> Owner:
        """From a request's auth.Principal. ValueError if it has neither id."""
        user_id = getattr(principal, "user_id", None)
        api_key_id = getattr(principal, "api_key_id", None)
        if not (user_id or api_key_id):
            raise ValueError("the credentials name neither a user nor an API key")
        return cls(user_id or api_key_id, user_id, api_key_id)


def params_hash(kind: str, params: dict, data_release: str | None) -> str:
    """What identical reports share: SHA-256 of kind, params and release."""
    blob = json.dumps(
        {"kind": kind, "params": params, "data_release": data_release},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def _aware(v: Any) -> Any:
    # SQLite hands timestamps back without their zone; they were UTC.
    return (
        v.replace(tzinfo=timezone.utc)
        if isinstance(v, datetime) and v.tzinfo is None
        else v
    )


def _row(r) -> dict | None:
    return None if r is None else {k: _aware(v) for k, v in r._mapping.items()}


def _insert(conn: Connection):
    return {"postgresql": postgresql.insert, "sqlite": sqlite.insert}.get(
        conn.dialect.name, insert
    )(report_table)


def metrics_columns(metrics: Mapping[str, Any] | None) -> dict:
    """report_job's status metrics as the table's columns."""
    m = metrics or {}
    rss = m.get("peak_rss_mb")
    return {
        "files_read": m.get("files"),
        "features_in_bbox": m.get("features"),
        "peak_rss_bytes": int(rss * 1024 * 1024) if rss is not None else None,
    }


class ReportStore:
    """``clock`` gives every timestamp, so the tests can move time."""

    def __init__(
        self,
        engine: Engine,
        *,
        clock: Callable[[], datetime] = utcnow,
        reuse_max_age: timedelta = timedelta(hours=24),
        give_up_after: timedelta = timedelta(hours=1),
    ):
        self.engine = engine
        self.clock = clock
        self.reuse_max_age = reuse_max_age
        self.give_up_after = give_up_after

    @contextmanager
    def _write(self) -> Iterator[Connection]:
        with self.engine.begin() as conn:
            if conn.dialect.name == "postgresql":
                conn.execute(text("SET TRANSACTION READ WRITE"))
            yield conn

    # ------------------------------------------------------------- the API

    def _reusable(
        self, conn: Connection, h: str, data_release: str | None, now: datetime
    ) -> dict | None:
        """The newest done original with this hash that may be reused."""
        t = report_table
        q = select(t).where(
            t.c.params_hash == h,
            t.c.status == "done",
            t.c.reused_from.is_(None),
            t.c.result_key.is_not(None),
        )
        if data_release is None:
            if self.reuse_max_age <= timedelta(0):
                return None
            q = q.where(t.c.finished_at >= now - self.reuse_max_age)
        return _row(conn.execute(q.order_by(t.c.finished_at.desc()).limit(1)).first())

    def submit(
        self, owner: Owner, kind: str, params: dict, data_release: str | None = None
    ) -> tuple[dict, bool]:
        """Queue a report for ``owner``, unless an identical one can answer.
        Returns the row, and whether it is a newly queued job, which the
        caller then sends to the worker."""
        t = report_table
        h = params_hash(kind, params, data_release)
        now = self.clock()
        mine = t.c.owner_id == owner.id
        who = {
            "owner_id": owner.id,
            "user_id": owner.user_id,
            "api_key_id": owner.api_key_id,
        }
        with self._write() as conn:
            active = conn.execute(
                select(t).where(mine, t.c.params_hash == h, t.c.status.in_(ACTIVE))
            ).first()
            if active is not None:
                return _row(active), False

            src = self._reusable(conn, h, data_release, now)
            if src is not None:
                if src["owner_id"] == owner.id:
                    return src, False
                copy = conn.execute(
                    select(t).where(
                        mine, t.c.reused_from == src["id"], t.c.status == "done"
                    )
                ).first()
                if copy is not None:
                    return _row(copy), False
                row = conn.execute(
                    insert(t)
                    .values(
                        **who,
                        kind=kind,
                        params=params,
                        params_hash=h,
                        data_release=data_release,
                        status="done",
                        created_at=now,
                        started_at=now,
                        finished_at=now,
                        result_key=src["result_key"],
                        result_bytes=src["result_bytes"],
                        outputs=src["outputs"],
                        reused_from=src["id"],
                    )
                    .returning(*t.c)
                ).first()
                return _row(row), False

            row = conn.execute(
                _insert(conn)
                .values(
                    **who,
                    kind=kind,
                    params=params,
                    params_hash=h,
                    data_release=data_release,
                    status="queued",
                    created_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=["owner_id", "params_hash"],
                    index_where=text(_ACTIVE_SQL),
                )
                .returning(*t.c)
            ).first()
            if row is None:  # an identical submit got in first
                row = conn.execute(
                    select(t).where(mine, t.c.params_hash == h, t.c.status.in_(ACTIVE))
                ).first()
                return _row(row), False
            return _row(row), True

    def _given_up(self, rows: list[dict]) -> list[dict]:
        """``rows``, with any job left queued or running past give_up_after
        marked failed."""
        cutoff = self.clock() - self.give_up_after
        stale = [
            r["id"] for r in rows if r["status"] in ACTIVE and r["created_at"] < cutoff
        ]
        if not stale:
            return rows
        t = report_table
        with self._write() as conn:
            done = {
                r["id"]: r
                for r in map(
                    _row,
                    conn.execute(
                        update(t)
                        .where(t.c.id.in_(stale), t.c.status.in_(ACTIVE))
                        .values(
                            status="failed",
                            finished_at=self.clock(),
                            error="the worker stopped without finishing it, every time it tried; "
                            "the box may need more memory than the worker has",
                        )
                        .returning(*t.c)
                    ),
                )
            }
        return [done.get(r["id"], r) for r in rows]

    def get(self, report_id: str, owner_id: str) -> dict | None:
        t = report_table
        with self.engine.connect() as conn:
            row = _row(
                conn.execute(
                    select(t).where(t.c.id == report_id, t.c.owner_id == owner_id)
                ).first()
            )
        return None if row is None else self._given_up([row])[0]

    def list(self, owner_id: str, limit: int = 50, offset: int = 0) -> list[dict]:
        t = report_table
        q = (
            select(t)
            .where(t.c.owner_id == owner_id)
            .order_by(t.c.created_at.desc(), t.c.id.desc())
            .limit(limit)
            .offset(offset)
        )
        with self.engine.connect() as conn:
            rows = [_row(r) for r in conn.execute(q)]
        return self._given_up(rows)

    # --------------------------------------------------------- the worker

    def _set(self, report_id: str, **values) -> bool:
        """Update the row; False if there is none (a job sent to the queue
        without one: rocktalk/ops/report_jobs.py)."""
        t = report_table
        with self._write() as conn:
            return (
                conn.execute(
                    update(t).where(t.c.id == report_id).values(**values)
                ).rowcount
                == 1
            )

    def mark_running(self, report_id: str, attempt: int) -> bool:
        return self._set(
            report_id,
            status="running",
            started_at=self.clock(),
            finished_at=None,
            attempts=attempt,
            error=None,
        )

    def mark_retrying(self, report_id: str, attempt: int, error: str) -> bool:
        """It failed, and the queue will deliver it again."""
        return self._set(
            report_id, status="queued", attempts=attempt, error=error[:MAX_ERROR_CHARS]
        )

    def mark_done(
        self,
        report_id: str,
        result_key: str,
        result_bytes: int,
        metrics: Mapping[str, Any] | None = None,
        outputs: Mapping[str, Any] | None = None,
    ) -> bool:
        return self._set(
            report_id,
            status="done",
            finished_at=self.clock(),
            result_key=result_key,
            result_bytes=result_bytes,
            outputs=outputs,
            error=None,
            **metrics_columns(metrics),
        )

    def mark_failed(
        self, report_id: str, error: str, metrics: Mapping[str, Any] | None = None
    ) -> bool:
        return self._set(
            report_id,
            status="failed",
            finished_at=self.clock(),
            error=(error or "failed")[:MAX_ERROR_CHARS],
            **metrics_columns(metrics),
        )

    def record(self, status: Mapping[str, Any]) -> bool:
        """Copy report_job.run_job's final status onto the row."""
        if status.get("status") == "done":
            return self.mark_done(
                status["id"],
                status["result_key"],
                status["result_bytes"],
                status.get("metrics"),
                status.get("outputs"),
            )
        return self.mark_failed(
            status["id"], status.get("error") or "failed", status.get("metrics")
        )
