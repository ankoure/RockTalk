"""Send report jobs to the Lambda worker, and check them against GET /report (#186).

    uv run python rocktalk/ops/report_jobs.py submit --bbox=-111.95,33.40,-111.85,33.49
    uv run python rocktalk/ops/report_jobs.py submit --bbox ... --classification bedrock --geometry
    uv run python rocktalk/ops/report_jobs.py status <id>
    uv run python rocktalk/ops/report_jobs.py fetch <id> [-o report.json]
    uv run python rocktalk/ops/report_jobs.py compare [--boxes small,county,state]

``submit`` puts a job on the report queue (terraform/report_worker.tf) and
waits for the worker's ``reports/<id>/status.json`` (rocktalk/api/report_job.py).

``compare`` is #186's acceptance check. It runs each of a fixed set of boxes
two ways: as a job, and through the deployed API's in-process GET /report.
Then it checks that the two documents are the same, and prints both timings.
The database is live and other sessions write to it, so a box that differs
is run once more before it counts as a mismatch. Its jobs' objects are
deleted afterwards unless ``--keep``.

With ``--invoke-url``, jobs go straight to a function instead of the queue:
the runtime interface emulator of a locally run worker image
(docs/deploy.md, "Report worker").

Reads AWS_PROFILE and BUCKET_NAME from .env like the other scripts, and the
API key from ROCKTALK_API_KEY or ~/.config/ngmdb/api_key. Results and
statuses are a few KB, so reading them here costs next to nothing in egress.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import time
import uuid
from pathlib import Path

QUEUE_NAME = "rocktalk-report-jobs"  # terraform/report_worker.tf
DEFAULT_API = "https://rocktalk.gtfscast.com"
API_KEY_FILE = Path.home() / ".config" / "ngmdb" / "api_key"

# name: (bbox, geometry). Boxes from docs/deploy.md's "Measured".
TEST_BOXES = {
    "small": ((-111.95, 33.40, -111.85, 33.49), False),  # Phoenix, 93 km²
    "small-geometry": ((-111.95, 33.40, -111.85, 33.49), True),
    "county": ((-112.5, 33.0, -111.5, 34.0), False),  # 1° over Phoenix, 10,300 km²
    "state": ((-73.5, 41.2, -69.9, 42.9), False),  # Massachusetts
}


def result_key(job_id: str) -> str:  # = api.report_job.result_key
    return f"reports/{job_id}/result.json.gz"


def status_key(job_id: str) -> str:  # = api.report_job.status_key
    return f"reports/{job_id}/status.json"


class Jobs:
    def __init__(self, invoke_url: str | None = None):
        import boto3
        from dotenv import load_dotenv

        load_dotenv()
        self.bucket = os.environ["BUCKET_NAME"]
        session = boto3.Session(
            profile_name=os.getenv("AWS_PROFILE") or None,
            region_name=os.getenv("AWS_REGION") or "us-east-1",
        )
        self.s3 = session.client("s3")
        self.sqs = session.client("sqs")
        self.invoke_url = invoke_url
        self._queue_url = os.getenv("REPORT_QUEUE_URL") or None

    @property
    def queue_url(self) -> str:
        if not self._queue_url:
            self._queue_url = self.sqs.get_queue_url(QueueName=QUEUE_NAME)["QueueUrl"]
        return self._queue_url

    def submit(self, params: dict, release: str | None = None) -> str:
        """``release``: the data release to read (#192); None reads the
        pipeline's tables. Jobs sent this way have no ``report`` row: that's
        POST /reports (#185)."""
        job = {
            "id": str(uuid.uuid4()),
            "kind": "report",
            "params": params,
            "release": release,
        }
        if self.invoke_url:
            import requests

            r = requests.post(self.invoke_url, json=job, timeout=960)
            r.raise_for_status()
            out = r.json()
            if out.get("errorMessage"):
                raise RuntimeError(f"invocation failed: {out}")
        else:
            self.sqs.send_message(QueueUrl=self.queue_url, MessageBody=json.dumps(job))
        return job["id"]

    def status(self, job_id: str) -> dict | None:
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=status_key(job_id))
        except self.s3.exceptions.NoSuchKey:
            return None
        return json.loads(obj["Body"].read())

    def wait(self, job_id: str, timeout: float = 1200, every: float = 2) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            st = self.status(job_id)
            if st and st["status"] in ("done", "failed"):
                return st
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"job {job_id}: no final status after {timeout:.0f} s "
                    f"(last: {st and st['status']})"
                )
            time.sleep(every)

    def result(self, job_id: str) -> dict:
        obj = self.s3.get_object(Bucket=self.bucket, Key=result_key(job_id))
        return json.loads(gzip.decompress(obj["Body"].read()))

    def delete(self, job_id: str) -> None:
        self.s3.delete_objects(
            Bucket=self.bucket,
            Delete={
                "Objects": [{"Key": result_key(job_id)}, {"Key": status_key(job_id)}]
            },
        )


def _params(bbox, classification=None, geometry=False) -> dict:
    minx, miny, maxx, maxy = bbox
    return {
        "minx": minx,
        "miny": miny,
        "maxx": maxx,
        "maxy": maxy,
        "classification": classification,
        "geometry": geometry,
    }


def _api_key() -> str:
    key = os.getenv("ROCKTALK_API_KEY") or (
        API_KEY_FILE.read_text().strip() if API_KEY_FILE.exists() else ""
    )
    if not key:
        sys.exit(f"no API key: set ROCKTALK_API_KEY or write one to {API_KEY_FILE}")
    return key


def api_report(api: str, key: str, params: dict) -> tuple[dict, float]:
    import requests

    q = {k: v for k, v in params.items() if v not in (None, False)}
    t = time.perf_counter()
    r = requests.get(
        f"{api.rstrip('/')}/api/report",
        params=q,
        headers={"X-API-Key": key},
        timeout=300,
    )
    r.raise_for_status()
    return r.json(), time.perf_counter() - t


def differences(a: dict, b: dict) -> list[str]:
    """What differs between two reports, dataset by dataset."""
    if a == b:
        return []
    out = []
    da = {d["id"]: d for d in a.get("datasets", [])}
    db = {d["id"]: d for d in b.get("datasets", [])}
    for i in sorted(da.keys() - db.keys()):
        out.append(f"only in the job: {i} {da[i].get('title')!r}")
    for i in sorted(db.keys() - da.keys()):
        out.append(f"only in /report: {i} {db[i].get('title')!r}")
    for i in sorted(da.keys() & db.keys()):
        if da[i] != db[i]:
            keys = sorted(
                k for k in da[i].keys() | db[i].keys() if da[i].get(k) != db[i].get(k)
            )
            out.append(f"dataset {i} differs in {', '.join(keys)}")
    if not out:
        out.append("same datasets and contents; the order or top-level fields differ")
    return out


def _summary(st: dict) -> str:
    m = st.get("metrics") or {}
    w = st.get("worker") or {}
    bits = [st["status"], f"{st.get('seconds')} s"]
    if w.get("cold_start"):
        steps = ", ".join(f"{k} {v}" for k, v in (w.get("setup_steps") or {}).items())
        bits.append(
            f"cold (setup {w.get('setup_seconds')} s"
            + (f": {steps})" if steps else ")")
        )
    if m:
        bits.append(
            f"{m.get('files')} files, {m.get('datasets')} datasets, "
            f"{m.get('features')} features, peak {m.get('peak_rss_mb')} MB"
        )
    if st.get("result_bytes") is not None:
        bits.append(f"{st['result_bytes']:,} bytes gzipped")
    if st.get("error"):
        bits.append(f"error: {st['error']}")
    return "; ".join(bits)


def cmd_submit(args) -> int:
    jobs = Jobs(args.invoke_url)
    bbox = [float(x) for x in args.bbox.split(",")]
    if len(bbox) != 4:
        sys.exit("--bbox is minx,miny,maxx,maxy")
    job_id = jobs.submit(
        _params(bbox, args.classification, args.geometry), args.release
    )
    print(job_id)
    if args.no_wait:
        return 0
    st = jobs.wait(job_id, timeout=args.timeout)
    print(_summary(st))
    return 0 if st["status"] == "done" else 1


def cmd_status(args) -> int:
    st = Jobs().status(args.id)
    if st is None:
        print(f"no status for {args.id} yet")
        return 1
    print(json.dumps(st, indent=1))
    return 0


def cmd_fetch(args) -> int:
    doc = Jobs().result(args.id)
    text = json.dumps(doc, indent=1, ensure_ascii=False)
    if args.output:
        Path(args.output).write_text(text)
        print(f"wrote {args.output}")
    else:
        print(text)
    return 0


def cmd_compare(args) -> int:
    jobs = Jobs(args.invoke_url)
    key = _api_key()
    names = args.boxes.split(",")
    unknown = [n for n in names if n not in TEST_BOXES]
    if unknown:
        sys.exit(f"unknown boxes: {', '.join(unknown)}; known: {', '.join(TEST_BOXES)}")
    failed = 0
    for name in names:
        bbox, geometry = TEST_BOXES[name]
        params = _params(bbox, geometry=geometry)
        for attempt in (1, 2):
            # /report first: the job reads the release it answered from.
            api_doc, api_s = api_report(args.api, key, params)
            job_id = jobs.submit(params, api_doc.get("release"))
            st = jobs.wait(job_id, timeout=args.timeout)
            diffs = (
                differences(jobs.result(job_id), api_doc)
                if st["status"] == "done"
                else [f"job {st['status']}: {st.get('error')}"]
            )
            if not args.keep:
                jobs.delete(job_id)
            if not diffs or attempt == 2:
                break
            print(f"  {name}: differs, running it again ({diffs[0]})")
        verdict = "same" if not diffs else "DIFFERENT"
        print(
            f"{name:15} {verdict:9} job: {_summary(st)} | /report {api_s:.2f} s, "
            f"{len(api_doc.get('datasets', []))} datasets"
        )
        for d in diffs[:20]:
            print(f"    {d}")
        failed += bool(diffs)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def jobs_args(p):
        p.add_argument(
            "--invoke-url",
            help="POST jobs to this function URL instead of the "
            "queue, e.g. a local image's emulator",
        )
        p.add_argument(
            "--timeout", type=float, default=1200, help="seconds to wait per job"
        )

    p = sub.add_parser("submit", help="put a job on the queue and wait for it")
    p.add_argument("--bbox", required=True, help="minx,miny,maxx,maxy")
    p.add_argument(
        "--classification", choices=["surficial", "bedrock", "mixed", "other"]
    )
    p.add_argument("--geometry", action="store_true")
    p.add_argument("--no-wait", action="store_true")
    p.add_argument(
        "--release",
        help="the data release to read (GET /api/release's id); "
        "without it, the pipeline's tables",
    )
    jobs_args(p)
    p.set_defaults(func=cmd_submit)

    p = sub.add_parser("status", help="print a job's status.json")
    p.add_argument("id")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("fetch", help="print or save a job's result")
    p.add_argument("id")
    p.add_argument("-o", "--output")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("compare", help="jobs against the API's /report, on fixed boxes")
    p.add_argument(
        "--boxes",
        default="small,small-geometry,county,state",
        help=f"comma-separated, of: {', '.join(TEST_BOXES)}",
    )
    p.add_argument("--api", default=os.getenv("ROCKTALK_API_URL") or DEFAULT_API)
    p.add_argument("--keep", action="store_true", help="keep the jobs' objects in S3")
    jobs_args(p)
    p.set_defaults(func=cmd_compare)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
