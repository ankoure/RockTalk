"""Report jobs (#185): submit a report, poll its status, download the result.

    POST /api/reports        queue a report, with GET /report's parameters as JSON.
                             202 and the new job; or 200 and an existing one, when
                             an identical report is queued, running or done
    GET  /api/reports/{id}   its status, timings and any error; when done, a
                             presigned link to the result in S3, and one to
                             each file its ``formats`` asked for (#187)
    GET  /api/reports/{id}/result
                             a done report's result, read from S3 by the API:
                             for the web app, which can't fetch the presigned
                             link (the bucket has no CORS rule)
    GET  /api/reports        the caller's reports, newest first

How a job runs:
1. POST /reports writes a row in the ``report`` table (report_store.py),
   with the data release being served, and puts the job on the report queue
   (SQS, terraform/report_worker.tf).
2. The Lambda worker (lambda_worker.py, #186) runs it with
   report_job.run_job on that release: the same report GET /report would
   answer, by bbox_report.build_report. It writes the JSON, gzipped, to
   ``s3://$BUCKET_NAME/reports/<id>/result.json.gz``. With ``formats`` it
   also writes the polygon exports and summary page (outputs.py) beside
   it, and lists them in the row's ``outputs``. Then it updates the row.
3. GET /reports/{id} reads the row, and signs a short-lived link to the
   result once it's done. The link saves the file as
   rocktalk-report-<id>.json (download_name). GET /reports/{id}/result
   relays the same gzipped bytes through the API. Each file gets a link of
   its own (``files``); those aren't relayed, as the web app only links to
   them.

SQS retries a job that failed unexpectedly (REPORT_JOB_MAX_ATTEMPTS), then
dead-letters it. Results are kept: a report is something its owner comes
back to, and a summary is a few KB.

Without REPORT_QUEUE_URL (development, or before Terraform has made the
queue) POST /reports answers 503. GET still works.

main.py includes ``make_router(current_release)`` in its `api` router, and
puts a ReportStore (``reports``), S3Results (``report_results``) and
ReportQueue (``report_queue``, or None) in app.state.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from botocore.config import Config as BotoConfig
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import StreamingResponse

from .auth import Principal, require_principal
from .bbox_report import ReportError, ReportParams
from .models import Error, Report, ReportJob, ReportJobList, ReportRequest
from .report_job import KIND_REPORT, Caps, check_job_area
from .report_store import Owner, utcnow


# ------------------------------------------------------------------ results


def s3_client(session, region: str):
    """An S3 client for report results, from a boto3 session. It signs with
    SigV4 explicitly: botocore still presigns S3 URLs with the legacy SigV2
    unless told otherwise, and S3 has deprecated SigV2 (newer buckets refuse
    it)."""
    return session.client(
        "s3", region_name=region, config=BotoConfig(signature_version="s3v4")
    )


class S3Results:
    """Presigned links to report results in the bucket."""

    def __init__(
        self,
        client,
        bucket: str,
        *,
        url_expires_s: int = 900,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.client = client
        self.bucket = bucket
        self.url_expires_s = url_expires_s
        self.clock = clock

    def url(
        self, key: str, filename: str | None = None, *, inline: bool = False
    ) -> tuple[str, datetime]:
        """A presigned GET for the key, and when it expires. Signed with the
        instance role's temporary credentials, so it can lapse sooner if
        those do. With a ``filename``, S3 answers it as an attachment of that
        name, so a browser saves the file instead of showing the JSON; with
        ``inline`` too, the browser shows it (the summary page)."""
        expires = self.clock() + timedelta(seconds=self.url_expires_s)
        params = {"Bucket": self.bucket, "Key": key}
        if filename:
            kind = "inline" if inline else "attachment"
            params["ResponseContentDisposition"] = f'{kind}; filename="{filename}"'
        url = self.client.generate_presigned_url(
            "get_object", Params=params, ExpiresIn=self.url_expires_s
        )
        return url, expires

    def open(self, key: str):
        """The object's body, to stream: the bytes as stored (gzipped)."""
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"]


class ReportQueue:
    """The report queue the Lambda worker reads (terraform/report_worker.tf)."""

    def __init__(self, client, url: str):
        self.client = client
        self.url = url

    def send(self, job: dict) -> None:
        self.client.send_message(QueueUrl=self.url, MessageBody=json.dumps(job))


def job_message(row: dict) -> dict:
    """The queue message for a report row: report_job.Job's shape, plus the
    release it runs on."""
    return {
        "id": row["id"],
        "kind": row["kind"],
        "params": row["params"],
        "release": row["data_release"],
    }


# ------------------------------------------------------------------- the API


def check_request(p: ReportRequest, caps: Caps) -> dict:
    """The parameters as the job carries them (``ReportParams.to_json``:
    formats in a fixed order, and left out when there are none), or 400 for
    a box the worker would refuse (report_job.Caps), before it is queued."""
    try:
        params = ReportParams.from_json(p.model_dump())
        check_job_area(params, caps)
    except ReportError as e:
        raise HTTPException(400, str(e)) from None
    return params.to_json()


def download_name(report_id: str) -> str:
    """What a downloaded result is saved as. The object is stored gzipped,
    but served with Content-Encoding: gzip, so browsers save the JSON."""
    return f"rocktalk-report-{report_id}.json"


def file_download_name(report_id: str, name: str) -> str:
    """What one of a report's files is saved as: rocktalk-report-<id>-geology.gpkg."""
    return f"rocktalk-report-{report_id}-{name}"


def files_view(row: dict, results: S3Results) -> list[dict]:
    """A done report's files (``outputs``), each with a fresh link. The
    summary page opens in the browser; the rest download."""
    out = []
    for f in (row.get("outputs") or {}).get("files") or []:
        url, _ = results.url(
            f["key"],
            file_download_name(row["id"], f["name"]),
            inline=f["name"].endswith(".html"),
        )
        out.append(
            {
                "format": f["format"],
                "name": f["name"],
                "content_type": f["content_type"],
                "bytes": f["bytes"],
                "download_url": url,
            }
        )
    return out


def job_view(row: dict, results: S3Results) -> dict:
    """A report row as ReportJob: timings, and fresh links when done."""
    created, started, finished = (
        row["created_at"],
        row["started_at"],
        row["finished_at"],
    )
    url = expires = None
    files: list[dict] = []
    withheld: list[str] = []
    if row["status"] == "done" and row["result_key"]:
        url, expires = results.url(row["result_key"], download_name(row["id"]))
        files = files_view(row, results)
        withheld = (row.get("outputs") or {}).get("withheld") or []
    return {
        "id": row["id"],
        "kind": row["kind"],
        "status": row["status"],
        "params": row["params"],
        "release": row["data_release"],
        "created_at": created,
        "started_at": started,
        "finished_at": finished,
        "queue_seconds": round((started - created).total_seconds(), 3)
        if started
        else None,
        "run_seconds": (
            round((finished - started).total_seconds(), 3)
            if started and finished
            else None
        ),
        "attempts": row["attempts"],
        "error": row["error"],
        "result_bytes": row["result_bytes"],
        "download_url": url,
        "download_expires_at": expires,
        "files": files,
        "withheld_datasets": withheld,
    }


def owner_of(principal: Principal) -> Owner:
    try:
        return Owner.of(principal)
    except ValueError as e:
        raise HTTPException(403, str(e)) from None


NOT_FOUND = {404: {"model": Error, "description": "No such report, or someone else's"}}


def make_router(current_release: Callable) -> APIRouter:
    """The /reports endpoints. ``current_release`` is main.py's dependency
    that resolves the data release a request reads."""
    router = APIRouter(tags=["reports"])

    @router.post(
        "/reports",
        status_code=202,
        response_model=ReportJob,
        summary="Submit a report job",
        responses={
            200: {
                "model": ReportJob,
                "description": "An identical report is already "
                "queued, running or done: that one",
            },
            400: {
                "model": Error,
                "description": "Invalid bounding box, or one larger than "
                "a report job accepts",
            },
            503: {
                "model": Error,
                "description": "Report jobs aren't set up on this server, "
                "or the job couldn't be queued",
            },
        },
    )
    def submit_report(
        body: ReportRequest,
        request: Request,
        response: Response,
        principal: Principal = Depends(require_principal),
        rel=Depends(current_release),
    ):
        """Queue what `GET /report` would answer for these parameters, on the
        data release being served now. Use it for boxes `/report` won't
        answer inline, or to keep the result.

        With `formats`, the job also makes the polygons in the box as a
        GeoPackage, GeoJSON or shapefile, and a summary page of their units.

        Poll `GET /reports/{id}` (the `Location` header) until `status` is
        `done` or `failed`; a done report has a `download_url`, and one in
        `files` for each format asked for. Submitting a
        report you already have queued or running returns that job, and an
        identical one already done is reused instead of run again; both
        answer 200."""
        state = request.app.state
        if state.report_queue is None:
            raise HTTPException(
                503, "report jobs aren't set up on this server (REPORT_QUEUE_URL)"
            )
        params = check_request(body, state.report_caps)
        row, created = state.reports.submit(
            owner_of(principal), KIND_REPORT, params, rel.id
        )
        if created:
            try:
                state.report_queue.send(job_message(row))
            except Exception as e:
                # Failed rather than left queued, so that submitting it again
                # tries again instead of returning this row.
                state.reports.mark_failed(row["id"], f"couldn't queue the job: {e}")
                raise HTTPException(
                    503, "couldn't queue the report job; try again"
                ) from None
        response.status_code = 202 if created else 200
        response.headers["Location"] = str(
            request.url_for("get_report", report_id=row["id"])
        )
        return job_view(row, state.report_results)

    def owned_row(request: Request, report_id: str, principal: Principal) -> dict:
        """The caller's report, or 404: for someone else's too, so ids can't
        be probed."""
        try:
            uuid.UUID(report_id)
        except ValueError:
            raise HTTPException(404, "report not found") from None
        row = request.app.state.reports.get(report_id, owner_of(principal).id)
        if row is None:
            raise HTTPException(404, "report not found")
        return row

    def report_id_param():
        return PathParam(
            ...,
            description="The `id` from `POST /reports`",
            json_schema_extra={"format": "uuid"},
        )

    @router.get(
        "/reports/{report_id}",
        response_model=ReportJob,
        summary="A report job's status",
        responses=NOT_FOUND,
    )
    def get_report(
        request: Request,
        report_id: str = report_id_param(),
        principal: Principal = Depends(require_principal),
    ):
        """Its status, timings and any error, and once it's done, a presigned
        link to download the result, and one for each of its `files`. The
        links expire within minutes; ask again for new ones."""
        return job_view(
            owned_row(request, report_id, principal), request.app.state.report_results
        )

    @router.get(
        "/reports/{report_id}/result",
        response_model=Report,
        summary="A done report's result",
        responses={
            **NOT_FOUND,
            200: {"description": "The report, gzipped (`Content-Encoding: gzip`)"},
            409: {"model": Error, "description": "The report isn't done"},
            502: {"model": Error, "description": "The result couldn't be read"},
        },
    )
    def get_report_result(
        request: Request,
        report_id: str = report_id_param(),
        principal: Principal = Depends(require_principal),
    ):
        """The JSON `GET /report` returns for the report's parameters: what
        `download_url` links to, through the API instead, for browsers on
        this site (the link is on another origin). It is sent gzipped, with
        `Content-Encoding: gzip`, whatever the request's `Accept-Encoding`."""
        row = owned_row(request, report_id, principal)
        if row["status"] != "done" or not row["result_key"]:
            raise HTTPException(409, f"the report is {row['status']}, not done")
        try:
            body = request.app.state.report_results.open(row["result_key"])
        except Exception:
            raise HTTPException(
                502, "couldn't read the report's result; try again"
            ) from None

        def chunks():
            try:
                yield from body.iter_chunks(64 * 1024)
            finally:
                body.close()

        # A result doesn't change once written, but it is the caller's own.
        return StreamingResponse(
            chunks(),
            media_type="application/json",
            headers={
                "Content-Encoding": "gzip",
                "Cache-Control": "private, max-age=3600",
            },
        )

    @router.get("/reports", response_model=ReportJobList, summary="Your report jobs")
    def list_reports(
        request: Request,
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        principal: Principal = Depends(require_principal),
    ):
        """The reports you have submitted, newest first, with download links
        for the done ones."""
        rows = request.app.state.reports.list(owner_of(principal).id, limit, offset)
        results = request.app.state.report_results
        return {
            "limit": limit,
            "offset": offset,
            "reports": [job_view(r, results) for r in rows],
        }

    return router
