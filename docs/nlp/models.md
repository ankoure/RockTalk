# Trained models in RockTalk: runs, write-back and serving (#236)

A model trained on the labelled records (#239) reads every map unit's
description and writes a record: the unit's lithology and GeoMaterial,
age, thickness, depositional environment, hazards, and the parts it names,
each with the sentence it came from. This page covers what happens to that
record once a model exists: where the model's files live, how it runs as a
pipeline step, what it may change in `map_unit`, and how the API and the
reports serve it.

| Piece | Where |
|---|---|
| Model files and card | `s3://$BUCKET_NAME/nlp/models/<name>/<version>/`, `rocktalk/nlp/artifacts.py` |
| The pipeline step | `rocktalk/nlp/extract.py` |
| Checking a record against its text | `rocktalk/nlp/record.py` |
| Tables | `model_run`, `map_unit_extraction` (migration 033) |
| Serving | `/units` (`record`, and filters `max_thickness_m`, `environment`, `hazard`); report summaries (#187) |
| Run log | [`results.md`](results.md) |

## Model files

Each trained model is a folder that is never overwritten:

```
s3://$BUCKET_NAME/nlp/models/<name>/<version>/
    card.md        the model card
    metrics.json   its scores on the gold set (#235)
    adapter/       the LoRA adapter          } whichever the model has
    merged/        the merged weights        }
    model.gguf     a quantised build, for CPU inference
```

The version is `<name>-<corpus version>-<git sha, 7 characters>`, e.g.
`encoder-2026-12-01-0123456`. That names the model, the training corpus it
was built from (#234), and the commit that trained it. A new corpus or a new
commit gives a new version, so retraining keeps every earlier model, and
each value in `map_unit_extraction` traces back to the files that wrote it
through `model_run.version`.

`card.md` is Markdown with a front matter block of `key: value` lines, as
Hugging Face model cards have:

```
---
name: encoder
version: encoder-2026-12-01-0123456
base_model: <Hugging Face repo id>
base_model_license: <its licence>
corpus_version: 2026-12-01
dataset_version: <the labelled dataset release, #243>
scheme_version: <the record schema it writes, #241>
terms_classes: [public_domain, attribution]
git_sha: 0123456789abcdef
---
```

Its sections are *Intended use*, *Training*, *Scores* and *Known failures*.
`terms_classes` says which licence classes of text (#233) it was trained on.

```sh
uv run python rocktalk/nlp/artifacts.py version encoder 2026-12-01 <sha>
uv run python rocktalk/nlp/artifacts.py check <local model dir>     # card, metrics, no TODO sections
uv run python rocktalk/nlp/artifacts.py publish <local model dir>   # refuses a version that exists
uv run python rocktalk/nlp/artifacts.py list [name]
uv run python rocktalk/nlp/artifacts.py fetch <name> <version> <dest dir>
```

`publish` uploads `card.md` last, so a folder with a card is a complete
upload, and `list` and `fetch` see only those. `fetch` reads through
`s3_cache`, which counts against a workstation's daily egress cap. A GGUF
build is gigabytes, so fetch it on the batch runner, where reads are free.

## The pipeline step

```
ingest_features.py -> harmonize_units.py run -> nlp/extract.py run -> publish_release.py
```

```sh
uv run python rocktalk/nlp/extract.py run --backend records:<dir> --dataset-id <uuid>
uv run python rocktalk/nlp/extract.py run --backend rules --publisher '%Utah%' --dry-run
uv run python rocktalk/nlp/extract.py inputs --dataset-id <uuid> --out inputs.jsonl
uv run python rocktalk/nlp/extract.py runs
uv run python rocktalk/nlp/extract.py report
```

A run is scoped like the ingest workers: `--dataset-id` (repeatable),
`--publisher` (an ILIKE pattern), or `--all`. With no scope it refuses to
run, because other sessions write to the same database. It skips:

- units with a hand-labelled record (`label_source = 'human'`): no model
  overwrites one;
- units whose input this model version has already read. The input is the
  description plus the context the model sees (unit code, name, age field),
  and `input_sha256` is its hash. A re-ingest or a changed description gives
  a new hash; `--redo` reads them all again.

Each distinct input goes to the model once, so a description that
several maps share costs one read. Each run that writes adds a `model_run`
row: model, version, corpus version, artifact URI, scope, commit, start and
finish, rows written, and the run's counts. It prints a line for
[`results.md`](results.md).

### Backends

- `records:<dir>`: records a model already wrote. Inference runs where the
  model is, such as the workstation GPU (#239). `inputs` writes the units to
  read as JSONL. The model writes `records.jsonl` next to its `card.md`,
  one `{"input_sha256": ..., "record": {...}}` per line, and this step loads
  them. A model whose output is Label Studio predictions (the encoder)
  converts them with `nlp.record.record_from_ls`.
- `rules`: the rule pre-annotator (`nlp/rules.py`) written as a record:
  the baseline every model has to beat (`rules-v1-<sha>`). Use it for
  trials on a scratch database, not the live one.

The trained models' own in-process backends join `BACKENDS` in
`extract.py` when #239 settles on one.

### What counts as verified

A model can write a quote the text doesn't have, or a term that isn't in a
vocabulary. `nlp/record.py` checks each value against the description
before anything is stored or written back:

- **The quote is in the text.** Matching ignores case, runs of whitespace,
  dash variants, and a hyphen at a line break (`aggra-\n dation`). The
  stored offsets are where it was found.
- **The term is in its vocabulary**: GeoMaterial (`harmonize.geomaterial`),
  depositional environment and hazard type (`nlp.rules`).
- **Numbers are read by code, not the model**: the thickness in metres from
  the quote (`as much as 10 ft` → at most 3.05 m), the age bounds from the
  quote through the GSA timescale (`harmonize.age.parse_age`).
- **A GeoMaterial needs evidence**: at least one lithology quote found in
  the text.

What fails is dropped and counted (`values_dropped`, and `summary.dropped`
with the reason), never stored as a value. The unit's thickness range is
the envelope over the statements about the whole unit: a thickness that a
relation ties to a part, such as a named member, is listed but not counted.

## Write-back

The record's GeoMaterial and its age bounds also go to `map_unit`, with
`geomaterial_method` / `age_method` = `'model'`, decided separately for
each:

| Stored answer | Model's value verified | Result |
|---|---|---|
| `source` or `manual` | either | kept |
| `rule` or `llm`, score ≥ 0.7 | either | kept |
| `rule` or `llm`, score < 0.7, or none | yes | model's value |
| `rule` or `llm`, score < 0.7, or none | no | kept |
| `model` (an earlier run) | yes, and the rules now score < 0.7 | this model's value |
| `model` | no, or the rules now score ≥ 0.7 | the rules' answer again |

0.7 is the harmoniser's review cut (`harmonize.REVIEW_THRESHOLD`). Scores
are stored as REAL, so they are compared rounded (`harmonize.above_cut`):
REAL 0.7 is 0.699999988 in binary, and an unrounded comparison counted
25,025 rule answers as under the cut where there are 10,485.

The issue's rule names only rule answers. `llm` answers under the cut are
replaceable too: the LLM pass writes them with the same score scale, and a
verified quote is better evidence than an unverified guess. `evidence`
holds the model version and the quote it read (`encoder-…: "gravel and sand"`).

`harmonize_units.py run` keeps a `'model'` answer while the rules' fresh
answer stays under the cut (`kept_values`), so re-harmonising doesn't undo
a model run. `--llm` doesn't ask the LLM about units with a model answer.

Each UPDATE carries the method and score it read, so a value that another
session changed in between is left alone and counted under `conflicts`.

## Tables (migration 033)

`model_run`: one row per run that wrote.

`map_unit_extraction`: one row per map unit, the record and what's served
from it.

| Column | Holds |
|---|---|
| `map_unit_id` | The unit (cascades on delete, so a re-ingest drops its records and the next run reads the new text) |
| `label_source` | `human` (a labeller, #243) or `model` |
| `model_run_id` | The run that wrote it; set exactly when `label_source = 'model'` |
| `scheme_version` | The record schema (#241) |
| `record` | The record as the model wrote it |
| `summary` | What's served: the checked values with quotes and sentences, and what was dropped |
| `input_sha256` | The hash of the input it was read from |
| `thickness_min_m`, `thickness_max_m`, `environments`, `hazards` | The filters `/units` uses, indexed |
| `values_kept`, `values_dropped` | The checks' counts |

The migration also adds `'model'` to the `geomaterial_method` and
`age_method` CHECKs, validated without a long lock (`NOT VALID`, then
`VALIDATE`).

## Releases and serving

`publish_release.py` copies `map_unit_extraction` for the released units and
the `model_run` rows they reference. A release published before migration
033 has neither table. The API checks for them in the release's own schema,
as it does for unit groups, and serves no records from such a release.

`/units` hits carry `record` (null when the unit has none): its source
(`human` or `model`), model version, schema version, and the GeoMaterial,
age, thickness, deposition and hazards, each value with its quote and
sentence. Filters:

- `max_thickness_m`: units whose greatest stated thickness is at most this
  many metres. A unit that states no maximum doesn't match.
- `environment=` (repeatable): any of these depositional environments.
- `hazard=` (repeatable): any of these hazard types.

A record filter on a release without records matches nothing, rather than
ignoring the filter.

The report summary (#187) lists each described unit's thickness range,
depositional environment and hazards, with the sentence each came from,
and says whether a person labelled it or a model read it, and which model.
The GeoPackage, GeoJSON and shapefile exports don't carry record columns
yet.
