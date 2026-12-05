# Label Studio results (cluster 9)

**What we found:** four parsers of the same `result` list, and two copies of "which annotation counts". **Effort:** M. **Payoff:** one reading of a Label Studio result; the UTF-16 offset fix reaches model scoring.

## Why

A Label Studio annotation or prediction carries a flat `result` list. A span is a `labels` item; its per-span choices are `choices` items with the same `id`; relations, the GeoMaterial, the flags and the note are items of their own. `nlp/` folds that list into spans three times, into three sets of types. Each copy has its own idea of which items are spans, and only one of them corrects Label Studio's UTF-16 offsets.

## Where it is

Paths are under `rocktalk/nlp/`.

| What | Where | Returns | Used by |
|---|---|---|---|
| `parse_result(result)` | `ls_export.py:49` | `Labels` (`Region`s, relations as id pairs, GeoMaterial path, flags, note) | `ls_checks`, `ls_progress`, `ls_tasks`, `transfer` |
| `parse_result(text, result)` | `labelstudio.py:239` | `(R.Span list, relations as indexes, GeoMaterial leaf, flags)` | `labelstudio.labelled` → `ls_model`, `encoder`, `score` |
| `parse_result(text, result)` | `build_dataset.py:269` | `(Region list, doc dict, errors)` | `build_dataset.parse_annotation` |
| `record_from_ls(text, result)` | `record.py:535` | a draft schema-v1 record | `nlp/extract.py`'s rules baseline (found while implementing; the review missed it) |
| `Region` | `ls_export.py:26`, `build_dataset.py:196` | two dataclasses with the same first five fields | |
| The annotation of record | `labelstudio.py:283` (in `labelled`), `build_dataset.py:424` (in `annotations`) | ground truth first, then the earliest | |
| The latest annotation | `ls_export.py:172` `final_annotation` | a different rule, on purpose | `ls_checks`, `ls_progress`, `ls_tasks`, `order` |

## What's the same, what varies

```
same:   walk the items → relation | span (labels) | per-span choices (same id)
        | geomaterial (taxonomy) | flags | note → attach choices to their span → sort by position
varies: what a span item is   – type == "labels" (ls_export, build_dataset)
                                from_name == "label" and it has a start (labelstudio)
        offsets               – trusted as given (ls_export) · sliced from the text (labelstudio)
                                checked against value.text, UTF-16 corrected (build_dataset)
        choices               – tuples (ls_export) · lists (labelstudio) · sorted lists (build_dataset)
        GeoMaterial           – the path (ls_export) · its leaf (the other two)
        extras                – a model's score (labelstudio); origins, errors, checked
                                THICKNESS → PART relations (build_dataset)
        a repeated id         – the last labels item wins (ls_export, labelstudio); the first (build_dataset)
```

## Design

`ls_export.py` is already "read Label Studio tasks, predictions and annotations", and imports nothing from `nlp`. It keeps the one parser; the other two become adapters over what it returns.

1. **`ls_export.fold_result(result) -> Labels`**: the item walk, in item order, tolerant of malformed items (it never raises on a missing `labels`, `start` or `id`). `Region` gains what the other two need: `labels` (every label on the item), `score`, and `origins` (the `origin` of each item with its id). `Labels` gains `geomaterial_origin` and `note_lines`.
2. **`ls_export.parse_result(result)`** = `fold_result` + the sort it has today. Its callers don't change.
3. **`ls_export.code_points(text)` and `offsets(text, start, end, want, index)`**: build_dataset's `_utf16_index` and `_offsets`, moved.
4. **`labelstudio.parse_result`** builds `R.Span`s from the regions, with offsets through `offsets()`.
5. **`build_dataset.parse_result`** keeps its checks (one known label per span, offsets that give back the text, THICKNESS → PART only) as a pass over the folded regions, and keeps its own `Region` (it carries `origin` and `part`, which are derived).
6. **`ls_export.submitted(task)`, `record_key(ann)` and `annotation_of_record(task)`**: the ground-truth-then-earliest rule, used by `labelstudio.labelled` and `build_dataset.annotations`. `final_annotation` uses `submitted` and keeps its own rule.

The mechanism is composition: one parsed value, and a small adapter per consumer. A single parser with a flag per consumer (`validate=`, `as_spans=`, `leaf=`) would be the sign that the three aren't the same idea; the fold is what they share, and the rest stays where it is used.

## Before / after

`labelstudio.parse_result`:

```python
for r in result:
    v = r.get("value") or {}
    if r.get("type") == "relation":
        rels.append((r["from_id"], r["to_id"]))
    elif r.get("from_name") == "label" and "start" in v:
        ...                                # 20 more lines: geomaterial, flags, choices, attach
order = sorted(regions, key=lambda k: (regions[k].start, -regions[k].end))
```

```python
lab = X.fold_result(result)
index = X.code_points(text)
spans = {}
for r in lab.regions:
    s, e = X.offsets(text, r.start, r.end, r.text, index) or (int(r.start), int(r.end))
    spans[r.id] = R.Span(r.label, s, e, text[s:e], {k: list(v) for k, v in r.choices.items()}, score=r.score)
```

## Decisions to make first

- **UTF-16 offsets in `labelstudio.parse_result`.** Today it slices `text[start:end]` as given, so after a character beyond the BMP every later span is one off. With `offsets()`, a span whose offsets don't give its `value.text` but do in UTF-16 units is corrected. Offsets that already give the text (our own predictions) are untouched. This is a fix, and it only changes spans that are wrong today.
- **What a span item is.** The labelling config has one `labels` control, named `label`, so "type is labels" and "from_name is label" pick the same items. The shared walk uses the type.
- **A repeated id.** The shared walk keeps the first `labels` item with an id (build_dataset's rule). Label Studio doesn't write two, so nothing real changes.
- **Which annotation counts** stays two rules. `final_annotation` (the latest) answers "what did the annotator last say", for progress and checks. The annotation of record (ground truth, else the earliest) answers "which labels are the gold". They are different questions, and `labelled`'s docstring says so.
- **The tie-break of the annotation of record.** `labelled` breaks a tie on `created_at` by numeric id; `build_dataset.annotations` by `str(id)`, where `"10" < "9"`. One key means one of them changes; numeric is the one that follows creation order.

## Steps

- [x] `ls_export`: `fold_result`, the wider `Region` and `Labels`, `code_points`, `offsets`.
- [x] `ls_export`: `submitted`, `record_key`, `annotation_of_record`; `final_annotation` uses `submitted`.
- [x] `labelstudio.parse_result` and `labelled` use them.
- [x] `build_dataset.parse_result` and `annotations` use them; `_utf16_index` and `_offsets` are gone.
- [x] `record.record_from_ls` uses `fold_result`.

### What changed from the design

- **A fourth reader, `record.record_from_ls`.** It is on the extraction path, and it now builds its record from the fold too. It keeps offsets as the result gives them, as before: `summarise` locates each quote in the text itself.
- **The new `Region` and `Labels` fields don't count in equality** (`compare=False`). A region built by hand (`transfer.py`, the tests) has no `labels` or `origins`, and must still equal the one parsed back from `to_result`.
- **The decisions above, as taken:**
  - `labelstudio.parse_result` corrects UTF-16 offsets. When offsets give the span's text neither way, it keeps them as given, as it did before; it has nowhere to report an error.
  - A span item is a `labels` item with an id. `labelstudio` used to want `from_name == "label"`, and `record_from_ls` both.
  - A repeated id keeps its first `labels` item.
  - The annotation of record breaks a tie on `created_at` by id as a number; an id that isn't a number sorts after those that are, as text. `build_dataset.annotations` changes only for annotations created in the same instant.
  - `final_annotation` keeps its rule (the latest).
- **Malformed items no longer raise in `ls_export.parse_result`'s fold** (a `labels` item with no id, label or offsets used to be a `KeyError`). `parse_result`'s sort still needs numeric offsets. `labelstudio.parse_result` leaves out a span with no label or no offsets; `build_dataset.parse_result` reports it, as before.
- **An error message changed slightly.** A span whose result has no `text` reads `don't give ''` where it read `don't give None`.

### Left as they are

- `ls_tasks.py:308–325` counts labels, choices and relations straight from prediction items, for the batch report. It tallies; it doesn't parse spans.
- **Two writers of a result**: `labelstudio.prediction` (from `R.Suggestions`) and `ls_export.to_result` (from `Labels`). They are the mirror of this cluster and a candidate for the same treatment; only two copies.

## Tests

| Code | Tests now |
|---|---|
| `ls_export.parse_result`, `to_result`, `final_annotation` | `tests/test_nlp_labelling_plan.py` |
| `labelstudio.parse_result`, `labelled` | `tests/test_nlp_model.py` |
| `build_dataset.parse_result`, `annotations`, the UTF-16 case (`t_astral`) | `tests/test_nlp_dataset.py` |

All should pass unchanged. Add: `labelstudio.parse_result` on the astral text; the three readers agree on one result; the annotation of record is the same from both callers.

Done: the 194 `tests/test_nlp_*` tests passed unchanged after each step, and the whole suite passes (3588 passed, 58 skipped). `record_from_ls` is covered by `tests/test_nlp_record.py`, also unchanged. Three tests added to `tests/test_nlp_dataset.py`:

- `test_the_three_readers_of_a_result_agree`: one result with UTF-16 offsets, a per-span choice, a dangling relation and flags, read by `ls_export`, `labelstudio` and `build_dataset`. Before this change `labelstudio` read the two shifted spans one character off.
- `test_fold_result_leaves_a_malformed_span_for_the_reader_to_judge`: two labels on one span, and offsets that don't give the text, come through the fold and become `build_dataset` errors.
- `test_one_annotation_of_record_for_the_dataset_and_the_models`: `build_dataset.annotations`, `labelstudio.labelled` and `annotation_of_record` pick the same one: the earliest, id 9 before 10 on a tie, ground truth first, never a skipped one.

## Done when

- `grep -n 'get("type") == "relation"\|kind == "relation"' rocktalk/nlp/*.py` finds the walk in `ls_export.py`, and the tally in `ls_tasks.py`. ✓
- `grep -rn 'was_cancelled' rocktalk/nlp` finds only `ls_export.py`. ✓
