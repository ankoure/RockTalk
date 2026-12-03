# Claude backends: Messages API and headless `claude -p` (cluster 3)

**What we found:** two near-verbatim pairs of classes that have already drifted. **Effort:** S–M. **Payoff:** about 150 lines; the failure-handling policy kept in one place.

## Why

Two modules each talk to Claude in two ways, through the Messages API and through headless Claude Code (`claude -p`). Both modules contain the same code for each way:

- the split between configuration errors (stop the run) and transient errors (skip the item);
- refusal and `max_tokens` handling;
- JSON parsing;
- the `claude -p` flag list;
- scrubbing `ANTHROPIC_*` from the environment;
- a throwaway working directory;
- the fatal HTTP statuses;
- aborting after N failures in a row.

The copies have started to drift: one aborts after 5 failures in a row, the other after 3. The next fix to one, such as a new fatal status or a change to a `claude -p` flag, will have to be made twice.

`descriptions/pdf_dmu_llm.py` already has the generic shape. Its backends are callables `(system, user, schema) -> dict | None`, and `LlmExtractor` wraps one (`extract_pdf_dmu.py:6485` reads `llm.backend.failures`). `harmonize/llm.py` folds the backend into the classifier instead.

## Where it is

Paths are under `rocktalk/`.

| | Messages API | `claude -p` |
|---|---|---|
| `harmonize/llm.py` | `ClaudeClassifier` (136) | `ClaudeCodeClassifier` (207) |
| `descriptions/pdf_dmu_llm.py` | `ApiBackend` (166) | `ClaudeCodeBackend` (229) |

`DEFAULT_MODEL = "claude-opus-5-5"` is defined twice, at `harmonize/llm.py:42` and `descriptions/pdf_dmu_llm.py:49`.

**Constructed by:**

- `units/harmonize_units.py:130`, `_llm(args)`, with `cls(model=, effort=)`
- `descriptions/extract_pdf_dmu.py:6494–6496`

**Attributes callers read:**

- `calls` and `failures`: `harmonize_units.py:321, 335, 336, 566`; `extract_pdf_dmu.py:6485`
- `api_equivalent_usd`: `harmonize_units.py:337`
- `usd`: `extract_pdf_dmu.py:6486`

## What's the same, what varies

```
same:   BadRequest/Authentication/PermissionDenied/NotFound → raise;
        RateLimit/APIStatus/APIConnection → failures += 1, return None
        stop_reason refusal|max_tokens → None;  first text block → json.loads → dict check
        claude -p flags: -p --model --effort --output-format json --tools "" --strict-mcp-config
                         --setting-sources "" --disable-slash-commands --no-session-persistence
        env without ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN; mkdtemp cwd + weakref.finalize
        FATAL_STATUSES {400, 401, 403, 404}; structured_output / is_error / subtype checks

varies (API)   harmonize: messages.create, max_tokens 4096, system as a cached block
               pdf_dmu:   messages.stream, max_tokens 32000, plain system string, tallies usd
varies (CLI)   harmonize: schema and system fixed at init, abort after 5, timeout 300 s,
                          log line names the unit, cost in api_equivalent_usd
               pdf_dmu:   schema and system per call, abort after 3, timeout 900 s, cost in usd
varies (both)  DEFAULT_EFFORT "low" (harmonize) vs "medium" (pdf_dmu); tempdir prefix
```

## Design

Move the generic backends to a neutral top-level module, `rocktalk/llm_backends.py`, next to `duckdb_s3.py` and `s3_cache.py`. Make the drifted values parameters. `harmonize/llm.py` then wraps a backend, as `LlmExtractor` already does in pdf_dmu.

The mechanism is composition. The two backends are interchangeable strategy objects behind one contract, and each consumer holds one.

```python
# rocktalk/llm_backends.py
DEFAULT_MODEL = "claude-opus-5-5"

class ApiBackend:
    """(system, user, schema) -> dict | None through the Messages API."""
    def __init__(self, model=DEFAULT_MODEL, effort="medium", client=None, *,
                 max_tokens=32000, cache_system=False): ...
    calls: int; failures: int; usd: float

class ClaudeCodeBackend:
    """The same contract through headless `claude -p`."""
    def __init__(self, model=DEFAULT_MODEL, effort="medium", claude_bin="claude", *,
                 timeout=900, max_consecutive_failures=3, run=subprocess.run,
                 tmp_prefix="claude-"): ...
    calls: int; failures: int; usd: float
```

`harmonize/llm.py` keeps both class names and their constructor signatures, so `harmonize_units._llm` and the tests don't change:

```python
class ClaudeClassifier:
    """Callable unit -> GeoResult | None for harmonize_geomaterial(llm=...)."""

    def __init__(self, model=DEFAULT_MODEL, effort=DEFAULT_EFFORT, client=None, *, backend=None):
        self.backend = backend or ApiBackend(model, effort, client, max_tokens=4096, cache_system=True)
        self.system, self.schema = _system_prompt(), _schema()

    def __call__(self, unit: dict) -> GeoResult | None:
        payload = self.backend(self.system, _unit_text(unit), self.schema)
        return to_result(payload, unit) if payload is not None else None

    calls = property(lambda self: self.backend.calls)
    failures = property(lambda self: self.backend.failures)
    api_equivalent_usd = property(lambda self: self.backend.usd)


class ClaudeCodeClassifier(ClaudeClassifier):
    def __init__(self, model=DEFAULT_MODEL, effort=DEFAULT_EFFORT, claude_bin="claude",
                 timeout=300, run=subprocess.run):
        super().__init__(backend=ClaudeCodeBackend(
            model, effort, claude_bin, timeout=timeout, max_consecutive_failures=5,
            run=run, tmp_prefix="harmonize-claude-"))
```

`descriptions/pdf_dmu_llm.py` re-exports `ApiBackend` and `ClaudeCodeBackend` from `llm_backends`, so `extract_pdf_dmu.py:6494` and the tests (`L.ApiBackend`, `L.ClaudeCodeBackend`) still work.

## Before / after

`harmonize/llm.py`, `ClaudeCodeClassifier`: about 105 lines of command building, subprocess handling and failure counting become the eight-line subclass above. `ClaudeClassifier.__call__` shrinks from about 45 lines to 3.

## Decisions to make first

- **Stream vs create in the API backend.** pdf_dmu streams because long documents run past the non-streaming timeout. Streaming harmonize's short calls is harmless, but it is a behaviour change. Alternatively add `stream: bool` and keep `create` for harmonize.
- **Prompt caching.** harmonize caches its system prompt and pdf_dmu doesn't. `cache_system` keeps both as they are. Turning caching on for pdf_dmu (its system prompt is the same on every call) is a separate decision, worth measuring with `usd`.
- **Thresholds and timeouts.** Abort after 5 vs 3, and timeouts of 300 s vs 900 s, look intentional: units are short and documents are long. Keep both as parameters, with each module's current value.
- **Log lines.** harmonize's failure log names the unit (`unit_code_norm`). The backend doesn't know about units. Log in the classifier when the backend returns `None`, or accept a generic line.
- **Usage tallying.** `ApiBackend` tallies `usd` from `resp.usage`. harmonize's API path doesn't today, so harmonize run stats would gain a cost figure. That's fine, but it's new.

## Steps

- [x] Create `rocktalk/llm_backends.py` with `ApiBackend`, `ClaudeCodeBackend`, `PRICES`, `price()` and `usd_for` from `pdf_dmu_llm.py`. The parameters default to pdf_dmu's current values.
- [x] In `pdf_dmu_llm.py`, re-export `ApiBackend`, `ClaudeCodeBackend` and `DEFAULT_MODEL` (`extract_pdf_dmu.py` and the tests import them from there).
- [x] Rewrite `ClaudeClassifier` and `ClaudeCodeClassifier` as adapters over a shared `LlmClassifier`, keeping their signatures and the `calls`, `failures` and `api_equivalent_usd` attributes.
- [x] `DEFAULT_MODEL` is defined once, in `llm_backends`. Each module keeps its `DEFAULT_EFFORT`.

### What changed from the design

- **`ApiBackend(stream=...)`.** pdf_dmu streams (the default); harmonize passes `stream=False` and keeps `messages.create`. There's no behaviour change for either.
- **Log lines keep naming the unit.** The backends' `__call__` takes an optional `label`, which harmonize sets to `unit_code_norm`. The warnings read as before ("claude -p failed for Qal: ..."), but they come from the `llm_backends` logger rather than `harmonize.llm` / `pdf_dmu_llm`.
- **`LlmClassifier` is a common base**, so `ClaudeCodeClassifier` isn't a subclass of `ClaudeClassifier`.
- **`BudgetExceeded` stays in `pdf_dmu_llm`.** Only `LlmExtractor` raises it. `price(model)` replaces the private `_FALLBACK_PRICE` lookup that `LlmExtractor` used.
- **One temporary-directory prefix**, `rocktalk-claude-`. There is no `tmp_prefix` parameter.
- **harmonize's API path now reports a cost.** `ApiBackend` tallies `usd` from `resp.usage`, so `harmonize_units` stats gain `llm_api_equivalent_usd` for `--llm-backend api` too. test_harmonize's fake response got a realistic `usage` and an assertion on the figure. test_extract_pdf_dmu passes unchanged.

## Tests

Both suites inject fakes (`client=`, `run=`) and should pass unchanged:

- `tests/test_harmonize.py:662–770`: `ClaudeClassifier(client=...)` and `ClaudeCodeClassifier(run=...)`. The test at 756 relies on aborting after 5.
- `tests/test_extract_pdf_dmu.py:1557` and `1605`: `ClaudeCodeBackend(run=...)` and `ApiBackend(client=...)`.

Add one test for the new parameters. For example, `ClaudeCodeBackend(max_consecutive_failures=2)` raises on the second failure.

## Done when

- `grep -rn '"--strict-mcp-config"\|anthropic.Anthropic()' rocktalk` finds only `llm_backends.py`. ✓
- test_extract_pdf_dmu passes without edits. test_harmonize's fake response needed `usage` for the new cost figure (see above). ✓
- `tests/test_llm_backends.py` covers `max_consecutive_failures`, `label`, `stream=False` with `cache_system`, and unknown-model pricing. ✓
