"""Run one report job and leave the result in S3 (#185, #186).

A job is a JSON object, the body of a message on the report queue:

    {"id": "<uuid>", "kind": "report",
     "params": {"minx": -71.2, "miny": 42.2, "maxx": -70.9, "maxy": 42.4,
                "classification": null, "geometry": false,
                "formats": ["gpkg", "summary"]},
     "release": "20261122-153000"}

``params`` are GET /report's, plus the files to make (``formats``, #187;
optional). ``release`` is the data release to read (#192),
the one the API was serving when the job was submitted; null or missing reads
the pipeline's tables, as the API does before any release is published.
``run_job`` builds the same report /report does (``bbox_report.build_report``,
through the ``build`` it's given) and writes under
``s3://$BUCKET_NAME/reports/<id>/``:

- ``result.json.gz``: the document GET /report would return, gzipped;
- with ``formats``, the files outputs.build_outputs makes (through the
  ``outputs`` it's given): ``geology.gpkg``, ``geology.geojson``,
  ``geology_shp.zip``, ``summary.html`` and ``summary.json``. The status's
  ``outputs`` lists them, with the maps the polygon files leave out;
- ``status.json``: ``running``, then ``done`` or ``failed``, with timings,
  the error, what the report read and which worker ran it.

It doesn't care what runs it: the Lambda (``lambda_worker.py``, #186) calls
it for each SQS message. A job submitted through POST /reports (#185) also
has a row in the ``report`` table, which the Lambda updates from the status
run_job returns (report_store.py).

Failures:

- ``ReportError`` (a bad box, or one over the cap) and ``JobTimeout`` are
  final. The status says ``failed`` and run_job returns normally, so the
  message is deleted and not retried.
- Anything else (the database or S3 unreachable, a bug) is raised, and the
  runner retries the job. Until the last attempt, the status says ``queued``
  with the error; after it, ``failed``.

SQS delivers a message at least once, so a job can occasionally run twice.
The second run writes the same result over the first.
"""

from __future__ import annotations

import gzip
import json
import os
import resource
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Report
from .bbox_report import ReportError, ReportParams, ReportStats, check_area
from .releases import check_release_id


KIND_REPORT = "report"
PREFIX = "reports"


def result_key(job_id: str) -> str:
    return f"{PREFIX}/{job_id}/result.json.gz"


def status_key(job_id: str) -> str:
    return f"{PREFIX}/{job_id}/status.json"


def file_key(job_id: str, name: str) -> str:
    """Where one of a job's files (``formats``) goes."""
    return f"{PREFIX}/{job_id}/{name}"


class JobTimeout(Exception):
    """The worker stopped the job before its runner's time limit (Lambda's
    15 minutes) would have killed it without a word."""


@dataclass(frozen=True)
class Caps:
    """Area caps for jobs (bbox_report.check_area); 0 is none. Jobs exist for
    the reports too big to answer inline, so these are looser than
    /report's."""

    max_area_km2: float = 10_000  # with geometry: the result is GeoJSON
    summary_max_area_km2: float = 0  # counts only


def check_job_area(params: ReportParams, caps: Caps) -> None:
    """ReportError for a box over the cap that applies to this job: the
    geometry cap when it reads every polygon (``params.polygons``)."""
    check_area(
        params.box,
        params.polygons,
        max_area_km2=caps.max_area_km2,
        summary_max_area_km2=caps.summary_max_area_km2,
        what="a report job",
        hint=" with geometry=true" if params.geometry else " with files (formats)",
    )


def caps_from_env() -> Caps:
    """REPORT_JOB_MAX_AREA_KM2 and REPORT_JOB_SUMMARY_MAX_AREA_KM2, else the
    defaults. The worker enforces them; the API checks them too, so that a
    box over them gets a 400 instead of a failed job."""

    def num(name: str, default: float) -> float:
        v = os.getenv(name)
        return float(v) if v not in (None, "") else default

    d = Caps()
    return Caps(
        max_area_km2=num("REPORT_JOB_MAX_AREA_KM2", d.max_area_km2),
        summary_max_area_km2=num(
            "REPORT_JOB_SUMMARY_MAX_AREA_KM2", d.summary_max_area_km2
        ),
    )


@dataclass(frozen=True)
class Job:
    id: str
    kind: str
    params: ReportParams
    release: str | None = None

    @staticmethod
    def job_id(body: Any) -> str:
        """The job's id, or ValueError: without one there's nowhere to
        write its status."""
        raw = body.get("id") if isinstance(body, Mapping) else None
        try:
            return str(uuid.UUID(str(raw)))
        except ValueError:
            raise ValueError(f"job has no valid id: {raw!r}") from None

    @classmethod
    def parse(cls, body: Any) -> Job:
        """ValueError without a valid id; ReportError for anything else wrong."""
        job_id = cls.job_id(body)
        kind = body.get("kind", KIND_REPORT)
        if kind != KIND_REPORT:
            raise ReportError(f"unknown job kind: {kind!r}")
        release = body.get("release")
        if release is not None:
            try:
                check_release_id(release if isinstance(release, str) else "")
            except ValueError as e:
                raise ReportError(str(e)) from None
        return cls(job_id, kind, ReportParams.from_json(body.get("params")), release)


def encode_result(doc: dict) -> bytes:
    """The report as GET /report sends it (models.Report, unset fields left
    out, compact JSON), gzipped."""
    out = Report.model_validate(doc).model_dump(
        mode="json", by_alias=True, exclude_unset=True
    )
    body = json.dumps(out, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return gzip.compress(body.encode(), mtime=0)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")


def _peak_rss_mb() -> float:
    # Linux reports kilobytes. A warm Lambda keeps its process, so this is
    # the peak over every job it has run, not just this one.
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


@dataclass
class _Status:
    s3: Any
    bucket: str
    job_id: str
    doc: dict = field(default_factory=dict)

    def write(self, **changes) -> dict:
        self.doc.update(changes)
        self.s3.put_object(
            Bucket=self.bucket,
            Key=status_key(self.job_id),
            Body=json.dumps(self.doc, indent=1).encode(),
            ContentType="application/json",
        )
        return self.doc


# Makes a job's files: outputs.build_outputs with the worker's engine and
# DuckDB, reading the release. Called as (params, release, out_dir, on_file)
# and returns outputs.Outputs; on_file(OutputFile, path) as each is written.
MakeOutputs = Callable[
    [ReportParams, str | None, Path, Callable[[Any, Path], None]], Any
]


def make_files(
    job: Job,
    outputs: MakeOutputs,
    s3: Any,
    bucket: str,
    clock: Callable[[], float] = time.time,
) -> dict:
    """Make the job's files in a temporary directory and upload each to
    ``reports/<id>/`` as soon as it's written, then delete it: Lambda's /tmp
    holds one at a time. Returns the status's ``outputs``: each file's
    format, name, key, type and size, and the datasets the polygon files
    leave out (#182)."""
    started = clock()
    files: list[dict] = []

    def upload(f: Any, path: Path) -> None:
        key = file_key(job.id, f.name)
        s3.upload_file(
            str(path), bucket, key, ExtraArgs={"ContentType": f.content_type}
        )
        path.unlink()
        files.append(
            {
                "format": f.format,
                "name": f.name,
                "key": key,
                "content_type": f.content_type,
                "bytes": f.bytes,
            }
        )

    with tempfile.TemporaryDirectory(prefix="report-") as tmp:
        made = outputs(job.params, job.release, Path(tmp), upload)
    return {
        "files": files,
        "withheld": list(made.withheld),
        "features": made.features,
        "seconds": round(clock() - started, 3),
    }


def run_job(
    body: Any,
    *,
    build: Callable[[ReportParams, ReportStats, str | None], dict],
    s3: Any,
    bucket: str,
    outputs: MakeOutputs | None = None,
    caps: Caps = Caps(),
    attempt: int = 1,
    max_attempts: int = 1,
    worker: Mapping | None = None,
    clock: Callable[[], float] = time.time,
) -> dict:
    """Run the job in ``body`` and return its final status.

    ``build(params, stats, release)`` makes the report dict
    (bbox_report.build_report with the worker's engine and DuckDB, reading
    ``release``); ``outputs`` makes the files its ``formats`` ask for
    (``MakeOutputs``); a job with formats fails without one. ``s3`` is a
    boto3 S3 client. ``attempt``
    counts from 1; on the last of ``max_attempts`` an unexpected error is
    recorded as ``failed`` before it is raised."""
    job_id = Job.job_id(body)
    started = clock()
    status = _Status(
        s3,
        bucket,
        job_id,
        {
            "id": job_id,
            "kind": body.get("kind", KIND_REPORT),
            "params": body.get("params"),
            "release": body.get("release"),
            "status": "running",
            "attempt": attempt,
            "started_at": _iso(started),
            "finished_at": None,
            "seconds": None,
            "result_key": None,
            "result_bytes": None,
            "outputs": None,
            "error": None,
            "metrics": None,
            "worker": dict(worker or {}),
        },
    )

    def finish(state: str, **changes) -> dict:
        t = clock()
        return status.write(
            status=state, finished_at=_iso(t), seconds=round(t - started, 3), **changes
        )

    stats = ReportStats()

    def metrics() -> dict:
        return {
            "files": stats.files,
            "datasets": stats.datasets,
            "features": stats.features,
            "seconds": stats.seconds,
            "peak_rss_mb": _peak_rss_mb(),
        }

    try:
        job = Job.parse(body)
        status.doc["params"] = job.params.to_json()
        check_job_area(job.params, caps)
        if job.params.formats and outputs is None:
            raise ReportError("this worker can't make files (formats)")
    except ReportError as e:
        return finish("failed", error=str(e))

    status.write()
    made = None
    try:
        doc = build(job.params, stats, job.release)
        data = encode_result(doc)
        key = result_key(job_id)
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType="application/json",
            ContentEncoding="gzip",
        )
        if job.params.formats:
            made = make_files(job, outputs, s3, bucket, clock)
    except (ReportError, JobTimeout) as e:
        return finish("failed", error=str(e), metrics=metrics())
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        if attempt >= max_attempts:
            finish("failed", error=error, metrics=metrics())
        else:
            status.write(
                status="queued",
                error=f"attempt {attempt} of {max_attempts}: {error}",
                metrics=metrics(),
            )
        raise
    return finish(
        "done",
        result_key=key,
        result_bytes=len(data),
        outputs=made,
        metrics=metrics(),
    )
