"""/readyz's checks (rocktalk/api/ready.py): deadline, cache, no pile-up; and the
queries its Postgres check runs (auth.READINESS_PROBES)."""

import os
import re
import threading
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from api.auth import LOOKUP_SQL, READINESS_PROBES, USER_LOOKUP_SQL
from api.ready import Readiness


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def counting(fn=lambda: None):
    calls = []

    def check():
        calls.append(1)
        return fn()

    return check, calls


def boom():
    raise ConnectionError("could not connect to server\nsecond line")


def test_all_pass():
    r = Readiness({"postgres": lambda: None, "s3": lambda: "anything"})
    assert r.status() == {"postgres": True, "s3": True}


def test_a_raising_check_fails_alone(caplog):
    r = Readiness({"postgres": boom, "s3": lambda: None})
    assert r.status() == {"postgres": False, "s3": True}
    # One line, with the exception type; the details stay in the log.
    assert (
        "postgres check failed: ConnectionError: could not connect to server"
        in caplog.text
    )
    assert "second line" not in caplog.text


def test_result_is_cached_for_ttl():
    clock = Clock()
    check, calls = counting()
    r = Readiness({"postgres": check}, ttl=10, clock=clock)
    r.status()
    clock.now += 9.9
    r.status()
    assert len(calls) == 1
    clock.now += 0.1
    r.status()
    assert len(calls) == 2


def test_a_failure_is_cached_too():
    clock = Clock()
    check, calls = counting(boom)
    r = Readiness({"postgres": check}, ttl=10, clock=clock)
    assert r.status() == {"postgres": False}
    assert r.status() == {"postgres": False}
    assert len(calls) == 1


def test_status_returns_a_copy():
    r = Readiness({"postgres": lambda: None})
    r.status()["postgres"] = False
    assert r.status() == {"postgres": True}


def test_slow_check_fails_by_the_deadline_and_isnt_restarted(caplog):
    release = threading.Event()
    clock = Clock()
    slow, calls = counting(lambda: release.wait(5))
    r = Readiness(
        {"postgres": slow, "s3": lambda: None}, timeout=0.05, ttl=10, clock=clock
    )
    try:
        assert r.status() == {"postgres": False, "s3": True}
        assert "postgres check took longer than 0.1 s" in caplog.text

        # Next probe while the first is still stuck: not started again, still failing.
        clock.now += 10
        assert r.status() == {"postgres": False, "s3": True}
        assert len(calls) == 1
        assert "still running from an earlier probe" in caplog.text
    finally:
        release.set()

    # Once it returns, the next probe runs it again.
    r._inflight["postgres"].result(timeout=5)
    clock.now += 10
    assert r.status() == {"postgres": True, "s3": True}
    assert len(calls) == 2


def test_concurrent_callers_share_one_run():
    started = threading.Event()
    release = threading.Event()

    def slow():
        started.set()
        release.wait(5)

    check, calls = counting(slow)
    r = Readiness({"postgres": check}, timeout=5)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(r.status())) for _ in range(5)
    ]
    threads[0].start()
    assert started.wait(5)
    for t in threads[1:]:
        t.start()
    release.set()
    for t in threads:
        t.join(5)
    assert results == [{"postgres": True}] * 5
    assert len(calls) == 1


# ------------------------------------------- the Postgres check's queries

MIGRATIONS = Path(__file__).resolve().parent.parent / "rocktalk" / "migrations"


def test_probes_are_the_request_lookups():
    """The check runs the very queries requests do, so it can't drift from
    them, with every bind parameter they name."""
    assert [sql for sql, _ in READINESS_PROBES] == [LOOKUP_SQL, USER_LOOKUP_SQL]
    for sql, params in READINESS_PROBES:
        assert set(re.findall(r"(?<!:):(\w+)", sql)) == set(params), sql


def test_probes_fail_until_the_migrations_the_code_needs_are_applied():
    """2026-11-22: LOOKUP_SQL joined app_user before migration 022 was applied.
    Every API key got a 500, while reading api_key alone passed."""
    url = os.getenv("ROCKTALK_TEST_PG_URL")
    if not url:
        pytest.skip("set ROCKTALK_TEST_PG_URL to run the probes on Postgres")
    schema = f"test_ready_{uuid.uuid4().hex[:8]}"
    admin = create_engine(url)
    with admin.begin() as c:
        c.execute(text('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"'))
        c.execute(text(f"CREATE SCHEMA {schema}"))
    e = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})

    def probe() -> bool:
        try:
            with e.connect() as conn:
                for sql, params in READINESS_PROBES:
                    assert conn.execute(text(sql), params).all() == []
            return True
        except Exception:
            return False

    try:
        with e.begin() as c:
            c.exec_driver_sql((MIGRATIONS / "016_api_key.sql").read_text())
            c.execute(
                text("SELECT 1 FROM api_key LIMIT 1")
            ).all()  # what the old check ran
        assert not probe()
        with e.begin() as c:
            c.exec_driver_sql((MIGRATIONS / "022_app_user.sql").read_text())
        assert probe()
    finally:
        e.dispose()
        with admin.begin() as c:
            c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()
