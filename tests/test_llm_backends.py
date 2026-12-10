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


# ---------------------------------------------------------------------------
# OllamaBackend: a fake POST, no server
# ---------------------------------------------------------------------------


def _post(*replies):
    """Fake llm_backends._post_json: each reply is (status, body) or an
    exception to raise."""
    replies, seen = list(replies), []

    def post(url, body, timeout):
        seen.append((url, body))
        r = replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    post.seen = seen
    return post


def _chat(content):
    return 200, {"message": {"role": "assistant", "content": content}}


def test_ollama_request_and_reply(monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    post = _post(_chat('{"x": 1}'))
    be = B.OllamaBackend("qwen3:30b-a3b", post=post)
    assert be("sys", "user", {"type": "object"}, label="Qal") == {"x": 1}
    url, body = post.seen[0]
    assert url == "http://localhost:11434/api/chat"
    assert body["model"] == "qwen3:30b-a3b"
    assert (body["stream"], body["think"]) == (False, False)
    assert body["format"] == {"type": "object"}
    assert body["options"]["temperature"] == 0
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert (be.calls, be.failures, be.usd) == (1, 0, 0.0)
    assert be.seconds >= 0


def test_ollama_host_from_env(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "10.0.0.5:11434")
    assert B.OllamaBackend("m", post=_post()).url == "http://10.0.0.5:11434"


def test_ollama_transient_failures_skip_the_item():
    be = B.OllamaBackend(
        "m",
        host="http://h",
        post=_post(
            (500, {"error": "out of memory"}),
            _chat("not json"),
            _chat('["a list"]'),
            TimeoutError(),
            B.urllib.error.URLError(TimeoutError("timed out")),
        ),
    )
    assert [be("s", "u", {}) for _ in range(5)] == [None] * 5
    assert (be.calls, be.failures) == (5, 5)


def test_ollama_configuration_errors_raise():
    be = B.OllamaBackend(
        "nope", host="http://h", post=_post((404, {"error": "model 'nope' not found"}))
    )
    with pytest.raises(RuntimeError, match="ollama pull nope"):
        be("s", "u", {})
    down = B.OllamaBackend(
        "m",
        host="http://h",
        post=_post(B.urllib.error.URLError(ConnectionRefusedError(61, "refused"))),
    )
    with pytest.raises(RuntimeError, match="not reachable"):
        down("s", "u", {})
