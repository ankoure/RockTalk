# Query by property: an LLM backend for `nlp/extract.py`, scored on gold, shown in Explore

## Context
Asked which direction to take RockTalk, the user chose "query by property": find units by thickness, depositional environment and hazards, not only by words in their descriptions.

Most of the plumbing for this is already merged (#236):
- `map_unit_extraction` and `model_run` tables (`rocktalk/migrations/033_model_extraction.sql`);
- the pipeline step `rocktalk/nlp/extract.py` with pluggable backends, record checks against the text (`rocktalk/nlp/record.py`), and write-back rules;
- `/units` filters `max_thickness_m`, `environment`, `hazard` (`rocktalk/api/search.py`, `rocktalk/api/main.py`);
- release copying (`rocktalk/publish/publish_release.py`).

What is missing is a model. `docs/nlp/results.md` lists no runs, the only backends are `rules` and `records:<dir>`, and the trained-model path (#239) waits on roughly 420 hours of hand labelling (#232). The web app does not use the filters or show records.

This plan fills the gap with an LLM backend, so records exist for the whole corpus now. Hand labelling shrinks to the 150-task blind gold set (#235), which scores the LLM the same way it would score a trained model. The trained encoder stays possible later, with the LLM's records as its silver training data.

## What the trials measured (2026-12-10)
Throwaway script, same prompt and schema for every model: 42 descriptions from `tests/fixtures/crosswalk/*.csv` and 40 Utah units from the database, each record checked with `record.summarise()`. Corpus: **62,241 distinct descriptions** on units with a code (35.9M characters, median 377).

| Model | Where | s / unit | Full corpus | Cost | Quality on the same units |
|---|---|---|---|---|---|
| `qwen3:14b` | Ollama, this Mac | 16.9 | ~12 days | $0 | Most values, most wrong ones: "not flood prone" as a flooding hazard, "1 to 2 km wide" as thickness |
| `qwen3:30b-a3b` | Ollama, this Mac | 3.5 | ~2.5 days | $0 | Fewer errors, misses more (environments, a real "flood prone") |
| `claude-haiku-5-5` | `claude -p`, subscription | 5.6 | ~4 days | API-equivalent ~$64 | Best of the three on 20 Utah units: 98 values kept, 3 dropped (30B: 76 / 4); right on ranges, parts, environments |

Findings that shape the build:
- Prompt v2 (empty lists are normal; exact word forms in quotes; negated hazards and width / elevation / incision are not thickness) cut the 14B's drops from 45 to 13 and its time from 24 to 17 s.
- Sending 4 requests at once to Ollama made the 30B slower (6.1 s / unit); run it one at a time.
- One 30B item listed all 23 environments. The extractor must throw such items away.
- `record.parse_thickness("0 to about 180 meters")` gives 180–180, not 0–180: a parser bug, not a model one.
- The quote check catches invented text ("as much as 30 m" where the text has none), but not misreadings of real text. Only the gold set measures those.

**Choice:** `claude-haiku-5-5` is the main model; `qwen3:30b-a3b` on Ollama is the free fallback. The gold set (step 2) confirms or overturns this.

## Approach

### 1. `llm` backend in `rocktalk/nlp/extract.py`
- New module `rocktalk/nlp/llm_extract.py`, modelled on `rocktalk/harmonize/llm.py`:
  - a system prompt (prompt v2 from the trials) holding the scheme-v1 guideline: the fields in `record.FIELDS`, the environment and hazard vocabularies, and the hard cases from #241 (clasts are not the unit's material; "as much as"; inferred deposition; negation; what is not thickness). It is identical on every call, so the API caches it and Ollama reuses its prefix;
  - a non-recursive JSON schema for the scheme-v1 record, every value carrying a verbatim quote. The dominant GeoMaterial is an `enum` of the vocabulary's names, without the definitions, to keep the cached prompt small;
  - the unit's code, name and age field go with the description as context; quotes must come from the description, which is what `summarise()` checks them against;
  - clean-up before a record leaves the extractor: drop deposition items naming more than 3 environments, and empty-quote items.
- `LlmExtractor` implements the `Extractor` protocol: `name = "llm"`, `version = llm-<model>-p<prompt version>-<git sha>`, so a model or prompt change reads every unit again. `corpus_version = None`, `artifact_uri = None`. A refusal or error gives `None` for that input.
- Registered in `BACKENDS` as `llm[:<spec>]`:
  - `llm` or `llm:claude-haiku-5-5`: `ApiBackend(cache_system=True)`, the Messages API;
  - `llm:claude-code/<model>`: `ClaudeCodeBackend`, the Claude Code login (a subscription);
  - `llm:ollama/<tag>`, e.g. `llm:ollama/qwen3:30b-a3b`: `OllamaBackend`.
- New `OllamaBackend` in `rocktalk/llm_backends.py`, same contract as `ApiBackend`: POST to `$OLLAMA_HOST/api/chat` (default `http://localhost:11434`), `stream: false`, `think: false`, `format: <schema>`, `temperature: 0`, `num_ctx` 8192. A refused connection or an unknown model raises; a timeout or bad JSON is a failure and returns `None`. `usd` stays 0; `seconds` totals the time spent waiting.
- Fix `parse_thickness` for "0 to about N".
- No change to write-back: `summarise()` drops any value whose quote is not in the text, and `extract.decide()` limits what reaches `map_unit`. `extract.py run --limit N` already exists.
- Later in this step: Message Batches in `ApiBackend` (50% off, results within 24 h) for the full run.

### 2. Score it on the gold set
- Label the 150 gold tasks blind in Label Studio (the user's work; `docs/nlp/labelling_plan.md`, `ls_progress.py` shows progress).
- Add `score` to `extract.py` (or extend `rocktalk/nlp/score.py`): turn a backend's records into `Labelled` spans with `record.locate()`, then reuse `score.score()` and `score.table()`. Check `record.py` and `ls_model.py` for an existing record-to-spans helper before writing one.
- Add the record-level comparisons `score.py`'s docstring says are still owed: thickness in metres and age-interval overlap.
- Score `rules`, `llm:ollama/qwen3:30b-a3b` and `llm:claude-code/claude-haiku-5-5` (the subscription is enough for 150 tasks) side by side in `docs/nlp/results.md`. Acceptance: the chosen backend beats `rules` on every label by overlap F1.

### 3. Run it
1. Pilot: `extract.py run --backend llm:claude-code/claude-haiku-5-5 --publisher '%Utah%' --limit 200 --dry-run`. Read kept/dropped counts and the backend's `usd`.
2. Fix the prompt on what the pilot drops, re-score on gold.
3. Full run, ~62k texts:
   - **Haiku 5.5 on the API through Message Batches**: about $32–40 at the measured token counts, under a day, on the batch runner (`rocktalk/ops/batch_run.py submit -- python rocktalk/nlp/extract.py run --backend llm:claude-haiku-5-5 --all`). Needs API credits, not the subscription: 62k automated calls are not what a subscription is for.
   - **Fallback, `qwen3:30b-a3b`**: ~2.5 days on this Mac, not the batch runner, which cannot reach Ollama here. `extract.py` reads unit text from the database, not S3, so the workstation's S3 cap does not apply. Run in shards (`--publisher`) under `caffeinate -i`; reruns skip inputs already read (`input_sha256`).
4. `publish_release.py`, so the release carries the records.

### 4. Explore: filters and the record
- `web/src/explore/panels.tsx`: in the search panel, add thickness (max metres), environment and hazard controls that pass `max_thickness_m`, `environment`, `hazard` to `/units`. Types are already in `web/src/api/schema.d.ts`. Let a search run on filters alone, with a box, if `/units` allows an empty `q`; check `search.py` first.
- `web/src/explore/UnitText.tsx` / `MapPopup.tsx`: under a unit's description, show its record (thickness, deposition, hazards) with each value's quoted sentence, labelled as read from the description by a model. This keeps PRODUCT.md's rule that the source's text is the primary record.
- `web/src/explore/links.ts`: carry the filters in the URL like `?q=`.

### Out of scope for now
- Semantic search (#237). It needs the same gold relevance set and is independent of this work.
- Colouring the map by a property. Needs the record's columns in the tiles (`rocktalk/publish/tile_schema.py`); worth doing once the records have proved accurate.
- Training the encoder (#239).

## Files
- New: `rocktalk/nlp/llm_extract.py`, `tests/test_llm_extract.py` (fake backend callable, as `harmonize/llm.py`'s tests do).
- Changed: `rocktalk/llm_backends.py` (`OllamaBackend`, later batches) and `tests/test_llm_backends.py` (fake HTTP, no live server), `rocktalk/nlp/extract.py`, `rocktalk/nlp/record.py` (`parse_thickness`) and `tests/test_nlp_record.py`, `rocktalk/nlp/score.py`, `docs/nlp/models.md`, `docs/nlp/results.md`, `web/src/explore/panels.tsx`, `UnitText.tsx`, `MapPopup.tsx`, `links.ts`, and their tests.

## Verification
- `uv run pytest tests/test_llm_extract.py tests/test_llm_backends.py tests -k "extract or record or score"`.
- `extract.py run --backend llm:claude-code/claude-haiku-5-5 --dataset-id <one Utah dataset> --dry-run`, the same with `llm:ollama/qwen3:30b-a3b`, then against a scratch database; `extract.py report` shows rows with a `model_run_id`.
- `GET /api/units?bbox=...&hazard=flooding&max_thickness_m=5` returns hits whose `record` matches the quoted sentences.
- `cd web && npm test`, then the `run` skill to drive Explore: apply a hazard filter, open a hit, see its record and quotes.

## Open questions
- Whether Haiku 5.5 clears the gold-set bar. If not: Sonnet 5.5 through Batches, about $200 for the corpus.
- Whether the GeoMaterial write-back should use the LLM's term at all, given `harmonize` already classifies GeoMaterial. The gold set's lithology scores decide.
