"""AWS Lambda handler that runs report jobs (#186).

The report queue (SQS) invokes it with one message at a time
(terraform/report_worker.tf); each message is a job for
``report_job.run_job``. It can also be invoked directly with a job as the
event, which runs it and returns its status: that's for testing.

The function is a container image (Dockerfile.worker) attached to private
subnets of the default VPC. They route to Crunchy Bridge over the VPC peering
(#196) and to S3 through a gateway endpoint, and nowhere else. So:

- DuckDB's extensions (httpfs, spatial, aws) are installed in the image, in
  ``DUCKDB_EXTENSION_DIRECTORY``. Autoinstall is off, so a missing one fails
  at once instead of waiting on extensions.duckdb.org.
- Lambda's filesystem is read-only except /tmp, so DuckDB's home and spill
  directories go there, and so do a job's files (``formats``, #187:
  outputs.build_outputs). Each file is uploaded and deleted as soon as it's
  written, so /tmp holds one at a time (report_job.make_files).
- S3 credentials are the function's role. Lambda puts them in the
  environment, where configure_s3's credential_chain finds them.

Environment (Terraform sets it):

    CONNECTION_STRING           Postgres, by its internal (i.) host
    BUCKET_NAME                 parquets under features/, results under reports/
    DUCKDB_EXTENSION_DIRECTORY  where the image installed the extensions
    DUCKDB_MEMORY_LIMIT         leave room for Python under the function's memory
    DUCKDB_THREADS              optional; DuckDB's default is one per vCPU
    REPORT_JOB_MAX_AREA_KM2, REPORT_JOB_SUMMARY_MAX_AREA_KM2   job area caps (report_job.Caps)
    REPORT_JOB_MAX_ATTEMPTS     the queue's maxReceiveCount
    FEATURES_BASE_URL           read the parquets from elsewhere (local testing)

The engine, the DuckDB connection and the S3 client are made on the first
invocation and kept while Lambda keeps the environment warm.

Each job reads the data release its message names (#192): that release's
schema goes first in the search_path of every transaction the report opens,
as the API's do. A job submitted through POST /reports (#185) has a row in
the ``report`` table; the worker marks it running, then done or failed, or
queued again when SQS will retry it (report_store.py). The role it connects
as, rocktalk_api, may update that table and nothing else.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Connection, text

from .features import CoveringCache, FeatureFile, query_feature_files
from .bbox_report import (
    ReportError,
    ReportParams,
    ReportStats,
    build_report,
    db_groups,
    db_units,
)
from .catalog import catalog
from .outputs import build_outputs
from .releases import SEARCH_PATH_SQL, schema_for
from .report_job import Job, JobTimeout, caps_from_env, run_job
from .report_store import ReportStore


log = logging.getLogger(__name__)
log.setLevel(logging.INFO)

# Stop a job this long before Lambda's time limit, so its status can still
# say why it failed.
TIMEOUT_MARGIN_S = 20

# Starts the WARNING line logged once for each job that ends failed. A
# metric filter in terraform/monitoring.tf counts these lines and an alarm
# emails about them (#194), so keep the phrase exactly as it is.
FAILED_LOG = "report job failed"

OUT_OF_TIME = (
    "the report ran out of time: stopped before Lambda's time limit. Try a smaller box."
)


@dataclass(frozen=True)
class _ReleaseDb:
    """What outputs.build_outputs opens its connections with: an engine
    whose connections read one data release, as State.db opens them."""

    state: State
    release: str | None

    def connect(self):
        return self.state.db(self.release)


@dataclass
class State:
    engine: Any
    duck: Any
    s3: Any
    bucket: str
    features_base_url: str | None
    s3_provider: str | None
    setup_seconds: float
    covering: CoveringCache
    store: ReportStore
    # Seconds per step of connect(), in order; they sum to setup_seconds.
    setup_steps: dict[str, float] = field(default_factory=dict)

    def feature_url(self, key: str) -> str:
        return f"{self.features_base_url or f's3://{self.bucket}'}/{key}"

    def query(self, sql: str, params: list) -> list[tuple]:
        # The connection itself, not a cursor: one job at a time per
        # environment, and interrupt() reaches only the connection's query.
        import duckdb

        try:
            return self.duck.execute(sql, params).fetchall()
        except duckdb.InterruptException:
            raise JobTimeout(OUT_OF_TIME) from None

    def query_files(self, files: list[FeatureFile], build) -> list[tuple]:
        return query_feature_files(files, build, self.query, self.covering)

    @contextmanager
    def db(self, release: str | None) -> Iterator[Connection]:
        """A connection whose transaction reads ``release``'s tables, or the
        pipeline's for None (main.py's _db does the same for the API)."""
        with self.engine.connect() as conn:
            if (
                release
                and conn.execute(
                    text(SEARCH_PATH_SQL),
                    {"schema": schema_for(release), "is_local": True},
                ).first()
                is None
            ):
                # Final: retrying won't bring a pruned release back.
                raise ReportError(
                    f"data release {release} no longer exists; submit the report again"
                )
            yield conn

    def build(
        self, params: ReportParams, stats: ReportStats, release: str | None
    ) -> dict:
        def rows(box, classification: str | None) -> list:
            with self.db(release) as conn:
                return catalog(conn, box, classification)

        return build_report(
            params.box,
            classification=params.classification,
            geometry=params.geometry,
            catalog=rows,
            query_files=self.query_files,
            feature_url=self.feature_url,
            units=db_units(lambda: self.db(release)),
            groups=db_groups(lambda: self.db(release)),
            release=release,
            stats=stats,
        )

    def outputs(self, params: ReportParams, release: str | None, out_dir, on_file):
        """The job's files (report_job.MakeOutputs), on the same DuckDB
        connection, so the timer's interrupt stops them too."""
        import duckdb

        try:
            return build_outputs(
                _ReleaseDb(self, release),
                self.duck,
                params.box,
                out_dir,
                feature_url=self.feature_url,
                formats=params.formats,
                classification=params.classification,
                cache=self.covering,
                on_file=on_file,
            )
        except duckdb.InterruptException:
            raise JobTimeout(OUT_OF_TIME) from None


def duckdb_config() -> dict:
    config: dict[str, Any] = {
        "home_directory": "/tmp",
        "temp_directory": "/tmp/duckdb",
        "autoinstall_known_extensions": False,
    }
    if ext := os.getenv("DUCKDB_EXTENSION_DIRECTORY"):
        config["extension_directory"] = ext
    if mem := os.getenv("DUCKDB_MEMORY_LIMIT"):
        config["memory_limit"] = mem
    if threads := os.getenv("DUCKDB_THREADS"):
        config["threads"] = int(threads)
    return config


@contextmanager
def _timed(steps: dict[str, float], name: str) -> Iterator[None]:
    t = time.perf_counter()
    try:
        yield
    finally:
        steps[name] = round(time.perf_counter() - t, 3)


def connect() -> State:
    """The engine, DuckDB and S3 client from the environment.

    Each step is timed (``State.setup_steps``). On Lambda a cold start's setup
    took 25 to 30 s, against under a second on a workstation, and setup makes
    no network calls (#186), so the steps' times say which files are slow to
    read from the image.
    """
    steps: dict[str, float] = {}
    with _timed(steps, "imports"):
        import boto3
        import duckdb
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool

        from rocktalk.duckdb_s3 import configure_s3

    region = os.getenv("AWS_REGION") or "us-east-1"
    with _timed(steps, "engine"):
        # NullPool: a frozen environment's pooled connections go stale, and a
        # report opens only two or three.
        engine = create_engine(
            os.environ["CONNECTION_STRING"],
            poolclass=NullPool,
            connect_args={"connect_timeout": 10},
        )
    with _timed(steps, "duckdb"):
        duck = duckdb.connect(database=":memory:", config=duckdb_config())
    # One extension at a time, so each has a time; configure_s3 then finds
    # httpfs and aws loaded. INSTALL is a no-op: they're in the image.
    for ext in ("spatial", "httpfs", "aws"):
        with _timed(steps, ext):
            try:
                duck.execute(f"INSTALL {ext}; LOAD {ext};")
            except duckdb.Error:
                if ext != "aws":
                    raise
                # Without aws, configure_s3 falls back to boto3's credentials.
    with _timed(steps, "s3_secret"):
        provider = configure_s3(duck, region=region)
    with _timed(steps, "s3_client"):
        s3 = boto3.client("s3", region_name=region)
    setup = round(sum(steps.values()), 3)
    log.info(
        "report worker ready in %.2f s (%s; duckdb s3 credentials: %s)",
        setup,
        ", ".join(f"{k} {v:.2f}" for k, v in steps.items()),
        provider,
    )
    return State(
        engine,
        duck,
        s3,
        os.environ["BUCKET_NAME"],
        (os.getenv("FEATURES_BASE_URL") or "").rstrip("/") or None,
        provider,
        setup,
        CoveringCache(),
        ReportStore(engine),
        steps,
    )


_state: State | None = None


def _get_state() -> tuple[State, bool]:
    global _state
    cold = _state is None
    if _state is None:
        _state = connect()
    return _state, cold


def run_one(
    state: State,
    body: Any,
    context: Any,
    *,
    attempt: int,
    max_attempts: int,
    worker: dict,
) -> dict:
    """run_job, with a timer that interrupts DuckDB before Lambda's limit, and
    the job's ``report`` row kept up to date."""
    job_id = Job.job_id(body)  # ValueError without one: nowhere to record anything
    state.store.mark_running(job_id, attempt)
    remaining_ms = context.get_remaining_time_in_millis() if context else None
    timer = None
    if remaining_ms is not None:
        timer = threading.Timer(
            max(1.0, remaining_ms / 1000 - TIMEOUT_MARGIN_S), state.duck.interrupt
        )
        timer.daemon = True
        timer.start()
    try:
        status = run_job(
            body,
            build=state.build,
            outputs=state.outputs,
            s3=state.s3,
            bucket=state.bucket,
            caps=caps_from_env(),
            attempt=attempt,
            max_attempts=max_attempts,
            worker=worker,
        )
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        if attempt >= max_attempts:
            state.store.mark_failed(job_id, error)
            log.warning(
                "%s: %s, on attempt %d of %d: %s",
                FAILED_LOG,
                job_id,
                attempt,
                max_attempts,
                error,
            )
        else:
            state.store.mark_retrying(
                job_id, attempt, f"attempt {attempt} of {max_attempts}: {error}"
            )
        raise
    finally:
        if timer:
            timer.cancel()
    state.store.record(status)
    if status.get("status") == "failed":
        # A final failure: a job rejected or out of time, or a release gone.
        log.warning("%s: %s: %s", FAILED_LOG, job_id, status.get("error"))
    log.info(
        "job %s",
        json.dumps(
            {
                k: status.get(k)
                for k in (
                    "id",
                    "status",
                    "seconds",
                    "result_bytes",
                    "outputs",
                    "error",
                    "metrics",
                    "attempt",
                )
            }
        ),
    )
    return status


def handler(event: dict, context: Any) -> dict:
    state, cold = _get_state()
    worker = {
        "runtime": "lambda",
        "function_version": getattr(context, "function_version", None),
        "request_id": getattr(context, "aws_request_id", None),
        "memory_mb": int(getattr(context, "memory_limit_in_mb", 0) or 0) or None,
        "cold_start": cold,
        "setup_seconds": state.setup_seconds if cold else 0.0,
        "setup_steps": state.setup_steps if cold else {},
        "s3_credentials": state.s3_provider,
    }
    max_attempts = int(os.getenv("REPORT_JOB_MAX_ATTEMPTS") or 2)

    if "Records" not in event:  # invoked directly with a job: run it once, no retries
        return run_one(state, event, context, attempt=1, max_attempts=1, worker=worker)

    failures = []
    for record in event["Records"]:
        attempt = int(record.get("attributes", {}).get("ApproximateReceiveCount") or 1)
        try:
            body = json.loads(record["body"])
            run_one(
                state,
                body,
                context,
                attempt=attempt,
                max_attempts=max_attempts,
                worker=worker,
            )
        except Exception:
            log.exception(
                "message %s failed on attempt %d of %d; SQS retries it, then "
                "dead-letters it",
                record.get("messageId"),
                attempt,
                max_attempts,
            )
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
