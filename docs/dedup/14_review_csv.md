# Review CSVs: read and write (cluster 14)

**What we found:** about a dozen writers and ten readers of the same shape; a private pair of helpers in one script, which is also the one that gets the encoding wrong. **Effort:** S. **Payoff:** about 70 lines; a review file saved from Excel reads the same in every script.

## Why

The `units/` scripts write CSVs for hand review (`run --csv`, `review`, `sample`, `evaluate --scored-out`) and read them back (`apply-review`, `evaluate`). Reviewers open them in a spreadsheet, which often saves them with a byte-order mark, so every reader opens with `utf-8-sig`. Every reader but one.

## Where it is

Paths are under `rocktalk/`.

**Writers** (make the folder, open with `newline=""` and UTF-8, `DictWriter(..., extrasaction="ignore")`, header, rows):

| Where | Makes the folder | Notes |
|---|---|---|
| `units/group_units.py:226` `write_pairs_csv` | yes | |
| `units/group_units.py:497` `cmd_sample` | yes | no `extrasaction` |
| `units/group_units.py:704` `cmd_evaluate` | no | columns from the first row |
| `units/canonical_units.py:347` `write_picks_csv` | no | |
| `units/canonical_units.py:591` `cmd_report` | no | |
| `units/canonical_units.py:680` `cmd_review` | yes | |
| `units/canonical_units.py:815` `cmd_sample` | yes | |
| `units/harmonize_units.py:552` `cmd_evaluate` | no | columns from every row |
| `units/seam_match.py:1332` `cmd_review` | yes | |
| `harmonize/evaluate.py:142` `write_sample` | yes | |
| `units/borrow_descriptions.py:864` `_write_csv` | yes | **no encoding given** |

**Readers** (open with `newline=""` and `utf-8-sig`, `DictReader`):

`units/group_units.py:553`, `:718`; `units/canonical_units.py:694`, `:859`; `units/harmonize_units.py:194`, `:427`; `units/seam_match.py:1045`, `:1393`, `:1399`; `harmonize/evaluate.py:335`; and `units/borrow_descriptions.py:872` `_read_csv`, **which gives no encoding**.

## What we found in borrow_descriptions

`_read_csv` opens with the locale's encoding and doesn't strip a BOM. A reviewed file saved by Excel as "CSV UTF-8" starts with one, so its first column is read as `﻿dataset_id`. `REVIEW_COLUMNS` starts with `dataset_id`, and `cmd_apply_review` (`:959`) reads `r["dataset_id"]`: it would fail with a `KeyError`. `_write_csv` writes in the locale's encoding, which is UTF-8 on the machines used so far.

## Design

Two functions in a top-level module beside `sampling.py` and `connect.py` (say `rocktalk/csvio.py`):

```python
def write_rows(path, rows: Iterable[Mapping], columns: Sequence[str] | None = None) -> None:
    """Rows to a UTF-8 CSV with a header. Makes the folder. Keys not in
    ``columns`` are left out; without ``columns``, every key, in first-seen order."""

def read_rows(path) -> list[dict]:
    """A CSV's rows. Reads a file saved with a byte-order mark (Excel's)."""
```

Filters and checks on the rows (`if label`, `raise SystemExit` on a bad verdict) stay at the call sites; they differ.

## Before / after

`seam_match.cmd_review`:

```python
args.out.parent.mkdir(parents=True, exist_ok=True)
with open(args.out, "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
```

```python
write_rows(args.out, rows, REVIEW_COLUMNS)
```

## Decisions to make first

- **`extrasaction="ignore"` everywhere.** `group_units.cmd_sample` and the two `--scored-out` writers don't pass it, so an extra key raises today. Their rows are built to the columns, so nothing is lost.
- **Leave these alone:** `harmonize_units.write_review` (`:213`) writes to a temp file and replaces, on purpose; `extract_pdf_dmu.write_review_queue` appends; `seam_match`'s `Writer` class (`:798`) keeps two files open across a run.
- **Making the folder** becomes the rule for the four writers that don't.

## Steps

- [x] `rocktalk/csvio.py` with tests (a BOM, a missing folder, extra keys).
- [x] borrow_descriptions: `_read_csv` and `_write_csv` are gone.
- [x] group_units, canonical_units, harmonize_units, seam_match, `harmonize/evaluate.py`.

### What changed from the design

Nothing in the design. Two readers the list above left out are converted too: `seam_match.SeamIndex.from_csv` (`:1045`, `:1050`) read the run's own two files as plain UTF-8. They now go through `read_rows` like the rest.

**The decisions, as taken:**

- Extra keys are left out everywhere. This is new for `group_units sample` and the two `evaluate --scored-out` writers, where an extra key used to raise.
- Every writer makes its folder. This is new for `canonical_units.write_picks_csv`, `canonical_units report --conflicts-csv` and the two `--scored-out` writers.
- `harmonize_units.write_review`, `extract_pdf_dmu.write_review_queue` and `seam_match`'s `Writer` are left alone.

### What behaves differently now

| Case | Before | Now |
|---|---|---|
| `borrow_descriptions apply-review`, `evaluate`, `sample --from-csv` on a file saved with a byte-order mark | the first column was `\ufeffdataset_id`; `apply-review` failed with a `KeyError` | read |
| `borrow_descriptions` on a machine whose locale isn't UTF-8 | read and written in the locale's encoding | UTF-8 |
| `group_units evaluate --scored-out` with no scored rows | `IndexError` | an empty file |
| `group_units evaluate --scored-out` columns | the first row's keys | every row's keys (the rows have the same keys, so the same) |
| A reader that looped over the open file | row by row | the whole file as a list first |

The last is the one cost: `SeamIndex.from_csv` reads a run's match file, the largest of these, into memory before indexing it. It indexes every row anyway.

14 lines shorter over the seven files, counting the new module (156 in, 170 out); the estimate was about 70. Most writers were five lines and are now two, but three of them built their rows inside the `with` block and now need a generator to hand over.

## Tests

`tests/test_borrow_descriptions.py`, `test_group_units.py`, `test_canonical.py`, `test_seam_match.py` and `test_harmonize.py` pass unchanged, and the whole suite passes (3642 passed, 58 skipped). Added:

- `tests/test_csvio.py`: a missing folder, extra keys and a generator of rows; columns from every row; a file as Excel saves it (a byte-order mark, CRLF, a quoted line break).
- `tests/test_borrow_descriptions.py`: `test_apply_review_reads_a_file_saved_with_a_byte_order_mark`.

## Done when

`grep -rn 'csv.DictReader\|csv.DictWriter' rocktalk/units rocktalk/harmonize` finds only the three left alone above (`harmonize_units.py:215`, `seam_match.py:799` and `:802`), the stdout writers (`unit_coverage.py:365`, `borrow_descriptions.py:531` and `:937`) and the lookup-table readers in `harmonize/age.py` and `harmonize/geomaterial.py`. ✓
