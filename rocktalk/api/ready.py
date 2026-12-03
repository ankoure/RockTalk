"""Readiness: can the API reach what its data endpoints need? (#194)

``GET /healthz`` is the liveness check. It answers whenever the process is
up and touches nothing else, so Docker's health check and deploy.sh's
``up --wait``, which use it, don't restart the container or fail a deploy
because Postgres is down.

``GET /readyz`` runs the checks here and answers 503 if any fails. Route 53's
health check watches it (terraform/monitoring.tf), so an email goes out in
the cases customers notice: the box, Caddy or the API container down,
Postgres unreachable or refusing the API's login, the credential lookups
failing (auth.READINESS_PROBES: a grant, or a migration not applied), or S3
unreadable.

Route 53 probes every 30 s from several regions, so a result is reused for
``ttl`` seconds: however many checkers ask, Postgres and S3 see one probe per
ttl. Each run waits at most ``timeout`` seconds, under Route 53's 2 s wait for
a response; a check that hasn't finished by then counts as failed. A check
still running from an earlier probe isn't started again, and counts as
failed, so a hung dependency can't pile up threads.

Kept free of env / S3 setup so tests can import it directly.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait


log = logging.getLogger(__name__)


class Readiness:
    """Runs named checks (callables that raise on failure) concurrently, with
    a deadline, and caches the result for ``ttl`` seconds."""

    def __init__(
        self,
        checks: dict[str, Callable[[], object]],
        *,
        timeout: float = 1.5,
        ttl: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.checks = checks
        self.timeout = timeout
        self.ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._result: dict[str, bool] | None = None
        self._at = 0.0
        self._inflight: dict[str, Future] = {}
        # One worker per check, and at most one run of each check at a time,
        # so nothing ever queues behind a hung check.
        self._pool = ThreadPoolExecutor(
            max_workers=max(1, len(checks)), thread_name_prefix="readyz"
        )

    def status(self) -> dict[str, bool]:
        """{check name: passed}, from cache if younger than ttl."""
        with self._lock:
            if self._result is None or self._clock() - self._at >= self.ttl:
                self._result = self._run()
                self._at = self._clock()
            return dict(self._result)

    def _run(self) -> dict[str, bool]:
        started: dict[str, Future] = {}
        for name, check in self.checks.items():
            prev = self._inflight.get(name)
            if prev is not None and not prev.done():
                log.warning(
                    "readyz: %s check still running from an earlier probe", name
                )
                continue
            started[name] = self._inflight[name] = self._pool.submit(check)
        wait(started.values(), timeout=self.timeout)

        result = {}
        for name in self.checks:
            f = started.get(name)
            ok = False
            if f is not None and f.done():
                exc = f.exception()
                if exc is None:
                    ok = True
                else:
                    first = str(exc).splitlines()[0] if str(exc) else ""
                    log.warning(
                        "readyz: %s check failed: %s: %s",
                        name,
                        type(exc).__name__,
                        first,
                    )
            elif f is not None:
                log.warning(
                    "readyz: %s check took longer than %.1f s", name, self.timeout
                )
            result[name] = ok
        return result
