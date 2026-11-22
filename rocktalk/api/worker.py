"""Report job worker (#185): runs the jobs POST /reports queues.

    python -m rocktalk.api.worker           # run jobs as they come (compose's `worker`)
    python -m rocktalk.api.worker --once    # run the oldest queued job, if any, and exit

Run it from the repo root (`uv run python -m rocktalk.api.worker`) with the
API's .env. It runs one job at a time:
1. It claims the oldest queued row (rocktalk/api/reports.py).
2. If an identical report finished recently, it reuses that result.
3. Otherwise it runs GET /report's code on the job's parameters
   (main.build_report), with the API's Postgres and DuckDB settings.
4. It writes the JSON, gzipped, to
   s3://$BUCKET_NAME/reports/<id>/result.json.gz.
5. It marks the row done, or failed with the error.

The job runs in a thread. Meanwhile the main thread updates the row's
heartbeat_at every HEARTBEAT_S, and touches ALIVE_PATH every second for the
container's health check. If the heartbeat stops for REPORT_JOB_STALE_S
(the worker was killed, say for memory), the next sweep queues the job
again. After REPORT_JOB_MAX_ATTEMPTS tries, the sweep fails it instead.

SIGTERM (docker stop, a deploy) puts the running job back in the queue
without counting the attempt, and exits. The next worker starts it over.

On the API box it runs as its own container, from the API image, with the
API's settings (compose.yaml; docs/deploy.md, "Report jobs"). #186 moves it
to Lambda.
"""

from __future__ import annotations

import argparse
import logging
import os
import resource
import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .reports import METRICS, ReportStore, S3Results, error_text, serialize_report

log = logging.getLogger("rocktalk.report_worker")

HEARTBEAT_S = 30.0
ALIVE_PATH = Path("/tmp/report-worker.alive")
# After an error in the loop itself (the database unreachable, say).
ERROR_BACKOFF_S = 10.0


def reset_peak_rss() -> None:
    """Restart the kernel's peak-RSS count (VmHWM), so it covers one job."""
    try:
        Path("/proc/self/clear_refs").write_text("5")
    except OSError:
        pass


def peak_rss_bytes() -> int | None:
    """Peak RSS since reset_peak_rss; without /proc, the process's peak."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    except (OSError, ValueError):
        return None


# compute(params, stats) -> the result's JSON. It may put files_read and
# features_in_bbox in stats.
Compute = Callable[[dict, dict], bytes]


class Worker:
    def __init__(self, store: ReportStore, results: S3Results, compute: Compute, *,
                 poll_s: float = 2.0, heartbeat_s: float = HEARTBEAT_S,
                 sweep_s: float = 60.0, alive_path: Path | None = None):
        self.store = store
        self.results = results
        self.compute = compute
        self.poll_s = poll_s
        self.heartbeat_s = heartbeat_s
        self.sweep_s = sweep_s
        self.alive_path = alive_path
        # True when a stop left a job's thread running: exit without cleanup.
        self.abandoned = False

    def _alive(self) -> None:
        if self.alive_path is not None:
            try:
                self.alive_path.touch()
            except OSError:
                pass

    def run_one(self, stop: threading.Event | None = None) -> bool:
        """Claim and run one job. False when the queue was empty."""
        stop = stop or threading.Event()
        job = self.store.claim()
        if job is None:
            return False
        jid = job["id"]
        log.info("report %s: started (attempt %d) %s", jid, job["attempts"], job["params"])

        src = self.store.find_result(job)
        if src is not None:
            self.store.finish(job, src["result_key"], src["result_bytes"], reused_from=src["id"])
            log.info("report %s: done, reusing report %s", jid, src["id"])
            return True

        stats: dict = {}
        outcome: dict = {}
        finished = threading.Event()

        def run() -> None:
            reset_peak_rss()
            try:
                outcome["result"] = self.results.put(jid, self.compute(job["params"], stats))
            except BaseException as e:  # whatever it was, the job failed with it
                outcome["error"] = e
            finally:
                stats["peak_rss_bytes"] = peak_rss_bytes()
                finished.set()

        t0 = time.monotonic()
        threading.Thread(target=run, name=f"report-{jid}", daemon=True).start()
        next_beat = t0 + self.heartbeat_s
        while not finished.wait(1.0):
            self._alive()
            if stop.is_set():
                self.store.release(job)
                self.abandoned = True
                log.warning("report %s: stopping; put back in the queue", jid)
                return True
            if time.monotonic() >= next_beat:
                next_beat += self.heartbeat_s
                try:
                    if not self.store.heartbeat(job):
                        log.warning("report %s: claim lost; its result will be discarded", jid)
                except Exception:
                    log.exception("report %s: heartbeat failed", jid)

        metrics = {k: stats.get(k) for k in METRICS}
        seconds = time.monotonic() - t0
        if "error" in outcome:
            e = outcome["error"]
            self.store.fail(job, error_text(e), metrics)
            log.error("report %s: failed after %.1f s: %s", jid, seconds, error_text(e),
                      exc_info=e)
        else:
            key, size = outcome["result"]
            if self.store.finish(job, key, size, metrics=metrics):
                log.info("report %s: done in %.1f s, %d files, %s bytes gzipped, peak RSS %s",
                         jid, seconds, metrics["files_read"] or 0, size,
                         metrics["peak_rss_bytes"])
            else:
                log.warning("report %s: finished after its claim was lost", jid)
        return True

    def sweep(self) -> None:
        requeued, failed = self.store.sweep_stale()
        if requeued or failed:
            log.warning("jobs whose worker went quiet: %d queued again, %d failed",
                        requeued, failed)

    def run_forever(self, stop: threading.Event) -> None:
        last_sweep = float("-inf")
        while not stop.is_set():
            self._alive()
            try:
                if time.monotonic() - last_sweep >= self.sweep_s:
                    last_sweep = time.monotonic()
                    self.sweep()
                busy = self.run_one(stop)
            except Exception:
                log.exception("report worker loop")
                stop.wait(ERROR_BACKOFF_S)
                continue
            if self.abandoned:
                return
            if not busy:
                stop.wait(self.poll_s)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--once", action="store_true",
                    help="run the oldest queued job, if there is one, then exit")
    ap.add_argument("--poll-s", type=float, default=2.0,
                    help="seconds between looks at an empty queue")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    # The API's settings, connections and /report code. Imported here, not at
    # the top, so the tests can import this module without them.
    from . import main as app

    def compute(params: dict, stats: dict) -> bytes:
        box = (params["minx"], params["miny"], params["maxx"], params["maxy"])
        return serialize_report(app.build_report(
            box, params.get("classification"), bool(params.get("geometry")), stats=stats))

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    with app.connected(with_tiles=False):
        worker = Worker(app.report_store(), app.report_results(), compute,
                        poll_s=args.poll_s, alive_path=ALIVE_PATH)
        if args.once:
            worker.sweep()
            worker.run_one(stop)
        else:
            log.info("report worker started; polling every %g s", args.poll_s)
            worker.run_forever(stop)
        if worker.abandoned:
            # The job's thread may still be inside DuckDB; closing the
            # connections under it could hang. Its row is already queued again.
            logging.shutdown()
            os._exit(0)
    log.info("report worker stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
