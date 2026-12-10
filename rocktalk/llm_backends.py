"""An LLM as a JSON function: ``(system, user, schema) -> dict | None``.

Three backends with that contract, used by ``harmonize/llm.py`` (#12),
``descriptions/pdf_dmu_llm.py`` (#6) and ``nlp/llm_extract.py``:

* :class:`ApiBackend` calls the Messages API with structured outputs.
  Needs Anthropic API credentials (``ANTHROPIC_API_KEY`` or an
  ``ant auth login`` profile), billed per token.
* :class:`ClaudeCodeBackend` runs headless Claude Code (``claude -p``), so it
  uses Claude Code's login, e.g. a Pro or Max subscription, and counts
  against that plan's usage limits instead.
* :class:`OllamaBackend` calls a local Ollama server (an open-weights model
  on this machine): no per-call cost, slower, weaker.

All share one failure policy. Configuration problems (a bad request, a
login or permission error, an unknown model) raise, because every later
call would fail the same way. Transient ones (rate limits, server errors,
timeouts, refusals, output cut off at ``max_tokens``, output that isn't a
JSON object) count in ``failures`` and return None, so the caller skips
that item. ``claude -p`` also raises after ``max_consecutive_failures`` in
a row: a usage limit or a broken login fails every later call too.

Each backend keeps ``calls``, ``failures`` and ``usd``, an approximate cost:
from the response's token usage on the API, and the per-run cost Claude
Code reports (what the same calls would cost on the API) for ``claude -p``;
always 0 for Ollama, which keeps ``seconds`` instead.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import weakref

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"

# USD per million tokens: (input, output). Cache reads/writes are billed
# at 0.1x / 1.25x input. Unknown models are priced as the dearest one so
# budgets stay conservative.
PRICES = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


def price(model: str) -> tuple[float, float]:
    """(input, output) USD per million tokens; the dearest for an unknown model."""
    return PRICES.get(model, max(PRICES.values()))


def usd_for(model: str, usage) -> float:
    """Approximate cost of one response from its ``usage``."""
    pin, pout = price(model)
    g = (
        (lambda k: getattr(usage, k, None) or 0)
        if not isinstance(usage, dict)
        else (lambda k: usage.get(k) or 0)
    )
    tokens_in = (
        g("input_tokens")
        + 1.25 * g("cache_creation_input_tokens")
        + 0.1 * g("cache_read_input_tokens")
    )
    return (tokens_in * pin + g("output_tokens") * pout) / 1e6


def _for(label) -> str:
    return f" for {label}" if label else ""


class ApiBackend:
    """Messages API backend.

    ``stream`` suits long requests, which can run past the non-streaming
    request timeout. ``cache_system`` marks the system prompt for prompt
    caching, for callers that send the same one on every call.
    """

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        effort: str = "medium",
        client=None,
        *,
        max_tokens: int = 32000,
        stream: bool = True,
        cache_system: bool = False,
    ):
        import anthropic

        self.anthropic = anthropic
        self.client = client or anthropic.Anthropic()
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.stream = stream
        self.cache_system = cache_system
        self.calls = 0
        self.failures = 0
        self.usd = 0.0

    def __call__(
        self, system: str, user: str, schema: dict, *, label=None
    ) -> dict | None:
        a = self.anthropic
        self.calls += 1
        if self.cache_system:
            system = [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
            ]
        request = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            # On a policy decline, re-run on the API's default fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        try:
            if self.stream:
                with self.client.beta.messages.stream(**request) as stream:
                    resp = stream.get_final_message()
            else:
                resp = self.client.beta.messages.create(**request)
        except (
            a.BadRequestError,
            a.AuthenticationError,
            a.PermissionDeniedError,
            a.NotFoundError,
        ):
            raise  # configuration problems: stop the run rather than skip every item
        except (a.RateLimitError, a.APIStatusError, a.APIConnectionError) as e:
            self.failures += 1
            log.warning("LLM call failed%s: %s", _for(label), e)
            return None
        self.usd += usd_for(self.model, resp.usage)
        if resp.stop_reason in ("refusal", "max_tokens"):
            self.failures += 1
            log.warning("LLM stop_reason=%s%s", resp.stop_reason, _for(label))
            return None
        text = next((b.text for b in resp.content if b.type == "text"), None)
        try:
            payload = json.loads(text) if text else None
        except json.JSONDecodeError:
            payload = None
        if not isinstance(payload, dict):
            self.failures += 1
            return None
        return payload


class ClaudeCodeBackend:
    """Same contract through headless Claude Code (``claude -p``).

    A JSON function, not an agent: no tools, MCP servers, settings, skills
    or saved session. It runs in an empty temporary directory so no project
    CLAUDE.md is read, and ``ANTHROPIC_API_KEY`` and ``ANTHROPIC_AUTH_TOKEN``
    are removed from its environment so Claude Code uses its own login
    rather than API billing.
    """

    FATAL_STATUSES = {400, 401, 403, 404}

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        effort: str = "medium",
        claude_bin: str = "claude",
        timeout: float = 900,
        run=subprocess.run,
        *,
        max_consecutive_failures: int = 3,
    ):
        self.model = model
        self.base = [
            claude_bin,
            "-p",
            "--model",
            model,
            "--effort",
            effort,
            "--output-format",
            "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "",
            "--disable-slash-commands",
            "--no-session-persistence",
        ]
        self.env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
        }
        self.timeout = timeout
        self._run = run
        self.max_consecutive_failures = max_consecutive_failures
        self.cwd = tempfile.mkdtemp(prefix="rocktalk-claude-")
        weakref.finalize(self, shutil.rmtree, self.cwd, True)
        self.calls = 0
        self.failures = 0
        self.usd = 0.0
        self._consecutive = 0

    def _fail(self, why: str, label) -> None:
        self.failures += 1
        self._consecutive += 1
        log.warning("claude -p failed%s: %s", _for(label), why)
        if self._consecutive >= self.max_consecutive_failures:
            raise RuntimeError(
                f"claude -p failed {self._consecutive} times in a row; last: {why}"
            )

    def __call__(
        self, system: str, user: str, schema: dict, *, label=None
    ) -> dict | None:
        self.calls += 1
        cmd = self.base + [
            "--json-schema",
            json.dumps(schema),
            "--system-prompt",
            system,
        ]
        try:
            p = self._run(
                cmd,
                input=user,
                capture_output=True,
                text=True,
                cwd=self.cwd,
                env=self.env,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            self._fail(f"timed out after {self.timeout}s", label)
            return None
        try:
            out = json.loads(p.stdout)
        except json.JSONDecodeError:
            why = f"exit {p.returncode}: {(p.stderr or p.stdout).strip()[:300]}"
            self._fail(why, label)
            return None
        self.usd += out.get("total_cost_usd") or 0.0
        if out.get("api_error_status") in self.FATAL_STATUSES:
            raise RuntimeError(
                f"claude -p: API error {out['api_error_status']}: {out.get('result')}"
            )
        payload = out.get("structured_output")
        if (
            out.get("is_error")
            or out.get("subtype") != "success"
            or not isinstance(payload, dict)
        ):
            self._fail(f"{out.get('subtype')}: {str(out.get('result'))[:300]}", label)
            return None
        self._consecutive = 0
        return payload


def _post_json(url: str, body: dict, timeout: float) -> tuple[int, dict]:
    """POST ``body`` as JSON; (HTTP status, decoded JSON body)."""
    req = urllib.request.Request(
        url, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except (json.JSONDecodeError, ValueError):
            return e.code, {"error": str(e)}


class OllamaBackend:
    """Same contract through a local Ollama server (``/api/chat``).

    The schema goes in ``format``, which Ollama turns into a grammar, so the
    reply is JSON in that shape. Thinking is off and temperature 0: the same
    input gives the same record. The system prompt comes first and is the
    same on every call, so the server reuses its cached prefix.

    A server that isn't running or a model that isn't pulled raises; a
    timeout or a reply that isn't a JSON object is a failure. Calls one at a
    time: sending several at once was slower on an M-series Mac.
    """

    def __init__(
        self,
        model: str,
        host: str | None = None,
        *,
        num_ctx: int = 8192,
        timeout: float = 600,
        post=_post_json,
    ):
        self.model = model
        self.url = (
            host or os.getenv("OLLAMA_HOST") or "http://localhost:11434"
        ).rstrip("/")
        if "://" not in self.url:  # OLLAMA_HOST may be host:port
            self.url = "http://" + self.url
        self.num_ctx = num_ctx
        self.timeout = timeout
        self._post = post
        self.calls = 0
        self.failures = 0
        self.usd = 0.0
        self.seconds = 0.0

    def _fail(self, why: str, label) -> None:
        self.failures += 1
        log.warning("Ollama call failed%s: %s", _for(label), why)

    def __call__(
        self, system: str, user: str, schema: dict, *, label=None
    ) -> dict | None:
        self.calls += 1
        body = {
            "model": self.model,
            "stream": False,
            "think": False,
            "format": schema,
            "options": {"temperature": 0, "num_ctx": self.num_ctx},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        t = time.monotonic()
        try:
            status, out = self._post(self.url + "/api/chat", body, self.timeout)
        except TimeoutError:  # reading the reply
            self._fail(f"timed out after {self.timeout}s", label)
            return None
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):  # connecting
                self._fail(f"timed out after {self.timeout}s", label)
                return None
            raise RuntimeError(
                f"Ollama at {self.url} is not reachable ({e.reason}); is it running?"
            ) from e
        finally:
            self.seconds += time.monotonic() - t
        if status == 404:
            raise RuntimeError(
                f"Ollama: {out.get('error') or 'not found'} (ollama pull {self.model})"
            )
        if status != 200:
            self._fail(f"HTTP {status}: {str(out.get('error'))[:300]}", label)
            return None
        text = (out.get("message") or {}).get("content")
        try:
            payload = json.loads(text) if text else None
        except json.JSONDecodeError:
            payload = None
        if not isinstance(payload, dict):
            self._fail(f"not a JSON object: {str(text)[:200]}", label)
            return None
        return payload
