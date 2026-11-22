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
  directories go there.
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
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

from .features import CoveringCache, FeatureFile, query_feature_files
from .bbox_report import ReportParams, ReportStats, build_report, db_units
from .catalog import catalog
from .report_job import Caps, JobTimeout, run_job


log = logging.getLogger(__name__)
log.setLevel(logging.INFO)

# Stop a job this long before Lambda's time limit, so its status can still
# say why it failed.
TIMEOUT_MARGIN_S = 20


def _env_float(name: str, default: float) -> float:
    v = os.getenv(name)
    return float(v) if v not in (None, "") else default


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

    def feature_url(self, key: str) -> str:
        return f"{self.features_base_url or f's3://{self.bucket}'}/{key}"

    def query(self, sql: str, params: list) -> list[tuple]:
        # The connection itself, not a cursor: one job at a time per
        # environment, and interrupt() reaches only the connection's query.
        import duckdb
        try:
            return self.duck.execute(sql, params).fetchall()
        except duckdb.InterruptException:
            raise JobTimeout("the report ran out of time: stopped before Lambda's "
                             "time limit. Try a smaller box.") from None

    def query_files(self, files: list[FeatureFile], build) -> list[tuple]:
        return query_feature_files(files, build, self.query, self.covering)

    def catalog(self, box, classification: str | None) -> list:
        with self.engine.connect() as conn:
            return catalog(conn, box, classification)

    def build(self, params: ReportParams, stats: ReportStats) -> dict:
        # The pipeline's tables, not a data release (#192): the worker doesn't
        # resolve the current release yet, so `release` stays null.
        return build_report(
            params.box, classification=params.classification, geometry=params.geometry,
            catalog=self.catalog, query_files=self.query_files, feature_url=self.feature_url,
            units=db_units(self.engine.connect), stats=stats)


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


def connect() -> State:
    """The engine, DuckDB and S3 client from the environment."""
    import boto3
    import duckdb
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from rocktalk.duckdb_s3 import configure_s3

    t = time.perf_counter()
    region = os.getenv("AWS_REGION") or "us-east-1"
    # NullPool: a frozen environment's pooled connections go stale, and a
    # report opens only two or three.
    engine = create_engine(os.environ["CONNECTION_STRING"], poolclass=NullPool,
                           connect_args={"connect_timeout": 10})
    duck = duckdb.connect(database=":memory:", config=duckdb_config())
    duck.execute("INSTALL spatial; LOAD spatial;")  # INSTALL: a no-op, it's in the image
    provider = configure_s3(duck, region=region)
    s3 = boto3.client("s3", region_name=region)
    setup = round(time.perf_counter() - t, 3)
    log.info("report worker ready in %.2f s (duckdb s3 credentials: %s)", setup, provider)
    return State(engine, duck, s3, os.environ["BUCKET_NAME"],
                 (os.getenv("FEATURES_BASE_URL") or "").rstrip("/") or None,
                 provider, setup, CoveringCache())


_state: State | None = None


def _get_state() -> tuple[State, bool]:
    global _state
    cold = _state is None
    if _state is None:
        _state = connect()
    return _state, cold


def caps_from_env() -> Caps:
    d = Caps()
    return Caps(max_area_km2=_env_float("REPORT_JOB_MAX_AREA_KM2", d.max_area_km2),
                summary_max_area_km2=_env_float("REPORT_JOB_SUMMARY_MAX_AREA_KM2",
                                                d.summary_max_area_km2))


def run_one(state: State, body: Any, context: Any, *, attempt: int, max_attempts: int,
            worker: dict) -> dict:
    """run_job, with a timer that interrupts DuckDB before Lambda's limit."""
    remaining_ms = context.get_remaining_time_in_millis() if context else None
    timer = None
    if remaining_ms is not None:
        timer = threading.Timer(max(1.0, remaining_ms / 1000 - TIMEOUT_MARGIN_S),
                                state.duck.interrupt)
        timer.daemon = True
        timer.start()
    try:
        status = run_job(body, build=state.build, s3=state.s3, bucket=state.bucket,
                         caps=caps_from_env(), attempt=attempt, max_attempts=max_attempts,
                         worker=worker)
    finally:
        if timer:
            timer.cancel()
    log.info("job %s", json.dumps({k: status.get(k) for k in (
        "id", "status", "seconds", "result_bytes", "error", "metrics", "attempt")}))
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
            run_one(state, body, context, attempt=attempt, max_attempts=max_attempts,
                    worker=worker)
        except Exception:
            log.exception("message %s failed on attempt %d of %d; SQS retries it, then "
                          "dead-letters it", record.get("messageId"), attempt, max_attempts)
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
