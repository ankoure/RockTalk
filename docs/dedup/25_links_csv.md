# Hand-edited CSVs in `links/` (cluster 25)

**What we found:** the helper exists, and two readers of hand-edited files don't use it. **Effort:** XS. **Payoff:** a file saved by Excel loads in `links/` as it does in `units/`.

## Why

[Cluster 14](14_review_csv.md) made `csvio.read_rows` the one way to read a CSV that a person edits: it opens the file as `utf-8-sig`, so the byte-order mark Excel writes is not read as part of the first column's name. That cluster covered `units/` and `harmonize/`. Two scripts in `links/` read hand-edited files and still open them themselves.

## Where it is

Paths are under `rocktalk/`.

**The helper:** `csvio.py:35` `read_rows(path) -> list[dict]`, and `csvio.py:18` `write_rows`.

**Not using it**

| Where | File it reads | With a byte-order mark today |
|---|---|---|
| `links/triage_status.py:219` `cmd_load_manual` | the manual triage CSV (`triage_manual.csv`) | the first column's name starts with `﻿`, so reading that column raises `KeyError` |
| `links/add_curated_links.py:51`, in `load_rows` | every CSV in the curated-links folder | the header check `reader.fieldnames != FIELDS` fails, so the file is refused |
| `links/hand_download_folders.py:107` | writes `index.csv` | not a reader; writes with the platform's default encoding, not UTF-8 |

Both readers call `path.open(newline="")` with no encoding.

## What's the same, what varies

```
same:   open a CSV a person edited, csv.DictReader, a dict per row
varies: add_curated_links checks the header against FIELDS and yields rows
        from several files; triage_status checks each row's status
```

## Design

No new code. Call `csvio.read_rows`, and keep each script's own checks on what it returns.

`add_curated_links.load_rows` checks `reader.fieldnames`. With `read_rows` it has rows, not a reader: check the first row's keys, and treat a file with a header and no rows as it is treated today.

## Before / after

`links/triage_status.py:219`:

```python
path = Path(args.csv)
with path.open(newline="") as f:
    rows = list(csv.DictReader(f))
```

```python
rows = read_rows(args.csv)
```

## Decisions to make first

- **The empty-file case in `add_curated_links`.** A CSV with only a header has no first row to check. Either accept it silently (no rows, nothing to do) or keep a direct `csv.DictReader` there with `encoding="utf-8-sig"`. The second is one argument and keeps the header check exact.
- **`hand_download_folders`' `index.csv`.** `csvio.write_rows` would write it as UTF-8 and make the folder. The columns come from the first row today; `write_rows` without `columns` takes every key of every row, which is the same when the rows are uniform.

## Steps

- [x] `triage_status.cmd_load_manual` → `csvio.read_rows`.
- [x] `add_curated_links.load_rows` → `encoding="utf-8-sig"` (first decision).
- [x] `hand_download_folders` → `csvio.write_rows`.

### The decisions, as taken

- **`add_curated_links` keeps its `csv.DictReader`**, opened as `utf-8-sig`, with a comment saying why it isn't `read_rows`. The header check stays exact, a file with a header and no rows is still nothing to do, and an error still names its line.
- **`hand_download_folders` calls `write_rows(root / "index.csv", out)`** with no `columns`. Its rows are built by one dict literal, so every key of every row is the first row's keys.

### What behaves differently

- A manual triage CSV or a curated-links CSV that starts with a byte-order mark loads. The first raised `KeyError: 'ngmdb_id'`; the second was refused with "header must be".
- Both are now read as UTF-8 whatever the platform's default encoding is, and `index.csv` is written as UTF-8. On Linux, where the default is UTF-8, those two are no change.

## Tests

`test_csvio.py` covers the byte-order mark. The existing tests call `add_curated_links.load_rows` on the real folder only.

New, `tests/test_links_csv.py` (8 tests):

- `add_curated_links.load_rows` on a folder of its own: the same rows with and without the mark; a wrong header and an empty file are refused, mark or not; a header and no rows gives nothing; a bad URL is reported with its line number.
- `triage_status.cmd_load_manual`, which had no test, with a stand-in for the engine: the rows upserted with and without the mark, a record not in `ngmdb_item` skipped, an unknown status refused.
- `hand_download_folders.main`, which had no test, with a stand-in for the engine: `index.csv`'s header, a non-ASCII publisher and title read back as UTF-8, and the record's folder made.

Four of the eight fail on the code as it was: the ones with the mark. The full suite passes: 4012 tests, 4004 before.

## Done when

`grep -rn 'csv.DictReader\|csv.DictWriter' rocktalk/links` finds only the `add_curated_links` reader with `utf-8-sig`. ✓
