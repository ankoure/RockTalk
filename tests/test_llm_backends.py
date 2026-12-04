"""The shared Claude backends (rocktalk/llm_backends.py). Offline: fake
clients and a fake subprocess.run. The callers' own suites cover each
consumer's settings (test_harmonize.py, test_extract_pdf_dmu.py)."""

import json
import logging
from types import SimpleNamespace

import pytest

import llm_backends as B


def _run(*outputs):
    """Fake subprocess.run replaying `claude -p --output-format json` stdout."""
    outputs = list(outputs)

    def run(cmd, **kw):
        out = outputs.pop(0)
        stdout = out if isinstance(out, str) else json.dumps(out)
        return SimpleNamespace(returncode=1, stdout=stdout, stderr="")

    return run


OK = {"subtype": "success", "is_error": False, "structured_output": {"x": 1}}


def test_consecutive_failures_limit_is_a_parameter():
    be = B.ClaudeCodeBackend(
        run=_run("boom", OK, "boom", "boom"), max_consecutive_failures=2
    )
    assert be("s", "u", {}) is None
    assert be("s", "u", {}) == {"x": 1}  # a success resets the count
    assert be("s", "u", {}) is None
    with pytest.raises(RuntimeError, match="2 times in a row"):
        be("s", "u", {})
    assert (be.calls, be.failures) == (4, 3)


def test_label_names_the_item_in_the_log(caplog):
    be = B.ClaudeCodeBackend(run=_run("boom", "boom"), max_consecutive_failures=9)
    with caplog.at_level(logging.WARNING, logger="llm_backends"):
        be("s", "u", {}, label="Qal")
        be("s", "u", {})
    assert [r.getMessage() for r in caplog.records] == [
        "claude -p failed for Qal: exit 1: boom",
        "claude -p failed: exit 1: boom",
    ]


def test_api_backend_create_and_cached_system():
    seen = {}

    def create(**kw):
        seen.update(kw)
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text='{"x": 1}')],
            usage={"input_tokens": 1_000_000},
        )

    client = SimpleNamespace(
        beta=SimpleNamespace(messages=SimpleNamespace(create=create))
    )
    be = B.ApiBackend(
        "claude-haiku-5-5",
        client=client,
        stream=False,
        cache_system=True,
        max_tokens=99,
    )
    assert be("sys", "user", {"type": "object"}) == {"x": 1}
    assert seen["system"] == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]
    assert seen["max_tokens"] == 99
    assert be.usd == pytest.approx(0.10)


def test_unknown_model_is_priced_as_the_dearest():
    assert B.price("claude-next") == max(B.PRICES.values())
