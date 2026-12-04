# `descriptions/` writers: the map_unit upsert, review queue, threshold and `_is_bold` (cluster 5)

**What we found:** three copies of the `map_unit` upsert statement, two review-queue writers, a constant defined twice, and a helper with a case-sensitivity difference. **Effort:** S–M. **Payoff:** the NUL-byte fix reaches every writer; one upsert statement to change when `map_unit` changes.

## Why

The PDF and document extractors each write `map_unit` rows with the same 11-column `INSERT … ON CONFLICT … DO UPDATE`. The copies have drifted, and the drift matters:

- **NUL bytes.** Only `extract_pdf_dmu` strips them. Postgres text columns reject NUL, and `test_write_map_units_drops_nul_bytes` exists because of that bug.
- **`unit_code_fold`.** Only `csd_units` updates it on conflict.

Separately, `csd_units` has its own copy of `write_review_queue` and of `REVIEW_THRESHOLD`. `kgs_legend` has its own `_is_bold`, and it checks for `"Bold"` case-sensitively where `extract_pdf_dmu` checks case-insensitively.

`extract_pdf_dmu.py` is already the shared module for this family: kgs_legend, vgs_legend and extract_fgs_ofr80 import `UnitRow`, `CodeSet`, `write_map_units`, `write_review_queue` and `_codes_from_dataset` from it.

## Where it is

Paths are under `rocktalk/descriptions/`.

| What | Copies |
|---|---|
| `INSERT INTO map_unit … ON CONFLICT` | `extract_pdf_dmu.py:5836` (in `write_map_units`, 5801); `vgs_legend.py:1284` (in `write_rows`, 1240); `csd_units.py:1521` (in `write_units`, 1487) |
| Review-queue CSV | `extract_pdf_dmu.py:5775` `write_review_queue` (imported by kgs and vgs); `csd_units.py:1552` `write_review_queue` (its own copy, with a different signature) |
| `REVIEW_THRESHOLD = 0.7` | `extract_pdf_dmu.py:159`; `csd_units.py:96` |
| `_is_bold` | `extract_pdf_dmu.py:771`; `kgs_legend.py:270` |

## What's the same, what varies

```
map_unit upsert
  same:   INSERT (dataset_id, unit_code_raw, unit_code_norm, unit_code_fold, name, age_text,
          description, description_source, source_filereference_id, source_locator,
          extraction_confidence)
          ON CONFLICT (dataset_id, unit_code_norm, description_source) DO UPDATE SET <same list>
  varies: extract_pdf_dmu  – "WHERE map_unit.source_locator->>'extractor' IS NULL" on the
                             update; strings pass through _db_text (drops NUL bytes)
          vgs_legend       – description_source hard-coded 'pdf_ocr'; no NUL stripping
          csd_units        – also SETs unit_code_fold; no NUL stripping
  per writer, stays separate:
          the DELETE policy (dmu: untagged PDF rows; vgs and csd: their own extractor's rows),
          the source_locator dict, dmu's best-row-per-code choice,
          vgs's replacement of rows with kerning-split text

review queue
  same:   rows under REVIEW_THRESHOLD; mkdir; header only if the file is new;
          bbox written as JSON; {**context, **asdict(row)}
  varies: csd also writes `paragraphs` as JSON; csd builds its context from (d, filereference_id)

_is_bold
  extract_pdf_dmu:  "bold" in span["font"].lower() or flags & 16
  kgs_legend:       "Bold" in span["font"]         or flags & 16
```

## Design

Keep it in `extract_pdf_dmu.py`, by the family's convention. The mechanism is parameters: the writers differ in data (source, locator, guard), and their DELETE policies stay in their own functions.

```python
_MAP_UNIT_UPSERT = """
    INSERT INTO map_unit (dataset_id, unit_code_raw, unit_code_norm, unit_code_fold,
                          name, age_text, description, description_source,
                          source_filereference_id, source_locator, extraction_confidence)
    VALUES (:dataset_id, :raw, :norm, :fold, :name, :age, :descr, :src, :frid,
            CAST(:loc AS jsonb), :conf)
    ON CONFLICT (dataset_id, unit_code_norm, description_source) DO UPDATE
       SET unit_code_raw = EXCLUDED.unit_code_raw, unit_code_fold = EXCLUDED.unit_code_fold,
           name = EXCLUDED.name, age_text = EXCLUDED.age_text,
           description = EXCLUDED.description,
           source_filereference_id = EXCLUDED.source_filereference_id,
           source_locator = EXCLUDED.source_locator,
           extraction_confidence = EXCLUDED.extraction_confidence,
           updated_at = NOW()
    {guard}
"""

def upsert_map_unit(conn, dataset_id, *, raw, norm, name, age, description, source,
                    filereference_id, locator: dict, confidence,
                    only_untagged: bool = False) -> None:
    """Insert or update one map_unit row. Strings lose NUL bytes (Postgres text
    can't hold them). only_untagged: an existing row another extractor tagged
    as its own is left alone."""


def write_review_queue(rows, path: Path, *, context: dict,
                       json_fields: Sequence[str] = ("bbox",)) -> int:
```

- **`write_map_units`** keeps its DELETE and best-row logic, and calls `upsert_map_unit(..., only_untagged=True)`.
- **`vgs_legend.write_rows`** keeps its kerning-split logic, and calls `upsert_map_unit(..., source="pdf_ocr")`.
- **`csd_units.write_units`** calls `upsert_map_unit(..., source=source)`. Its `write_review_queue` becomes a call to the shared one with `context={"ngmdb_id": ..., "dataset_id": ..., "filereference_id": ...}` and `json_fields=("bbox", "paragraphs")`.
- **csd imports `REVIEW_THRESHOLD`** from `extract_pdf_dmu`.
- **`kgs_legend` imports `_is_bold`**, if the change is accepted (see below).

## Before / after

`csd_units.py:1519–1548`: 30 lines of SQL and parameters become

```python
upsert_map_unit(
    conn, dataset_id,
    raw=u.unit_code_raw, norm=u.unit_code_norm, name=u.name, age=u.age_text,
    description=u.description, source=source, filereference_id=filereference_id,
    locator=loc, confidence=u.extraction_confidence,
)
```

## Decisions to make first

- **NUL stripping for vgs and csd.** I believe this is a fix, not a change. csd reads binary Word `.doc` files, which are where NUL bytes most often show up, and vgs reads OCR output.
- **Updating `unit_code_fold` on conflict.** fold is derived from `unit_code_norm`, which is part of the conflict key, so the update only matters if `fold_unit_code` changes between runs. Take csd's version and always update it.
- **`_is_bold` in kgs.** The case-sensitive check misses fonts named like `…-bold` or `ARIALBOLD`, although the `flags & 16` fallback usually catches them. Making kgs case-insensitive could change which KGS lines count as headings, so make this its own commit and rerun `tests/test_kgs_legend.py`. Probably a bug, but confirm it on the test PDFs rather than merging the two silently.
- **The `{guard}` placeholder** puts SQL into the template, but only one of two fixed strings, never user input. An alternative is two module-level constants.

## Steps

- [x] `extract_pdf_dmu.py`: `upsert_map_unit` holds the one statement, and `write_review_queue` takes `json_fields`. `write_map_units` keeps its DELETE and best-row choice, and calls `upsert_map_unit(..., only_untagged=True)`.
- [x] `vgs_legend.write_rows` keeps its kerning-split replacement, and calls `upsert_map_unit(..., source="pdf_ocr")`.
- [x] `csd_units.write_units` calls `upsert_map_unit(..., source=source)`. Its own `write_review_queue` is gone; `run_dataset` calls the shared one with its `ngmdb_id`/`dataset_id`/`filereference_id` context and `json_fields=("bbox", "paragraphs")`.
- [x] `kgs_legend` imports `_is_bold` from `extract_pdf_dmu`. This goes in its own commit.

### What changed from the design

- **csd doesn't import `REVIEW_THRESHOLD`; it deletes it.** Its only use was its own `write_review_queue`. The shared one applies `extract_pdf_dmu`'s, which is the same 0.7.
- **csd imports `extract_pdf_dmu` at module level**, as kgs and vgs do, so its one lazy import (`ocr_to_pdf` in `ocr_pdf`) moved up too. pymupdf is a main dependency and csd ships in no image. Importing the module adds about 60 ms to csd's start.
- **No `{guard}` placeholder.** `upsert_map_unit` appends the fixed `WHERE map_unit.source_locator->>'extractor' IS NULL` when `only_untagged` is set.
- **One parameter name per column.** The statement binds `:dataset_id`, `extract_pdf_dmu`'s name; vgs and csd bound `:id`. Each caller still passes its own values: dmu's `raw or norm` and `description or None`, vgs's `str(filereference_id)`.
- **`write_review_queue` takes any row dataclass** with `extraction_confidence` (dmu's `UnitRow`, csd's `Unit`); its `rows` annotation is gone.
- **NUL bytes: the text columns only.** `source_locator` is serialised by `json.dumps`, which writes NUL as `\u0000`, and jsonb rejects that too. No locator carries document text except vgs's OCR box labels, so this is as it was.
- **`_is_bold`, checked on real sheets.** The 109 PDFs in the local S3 cache have 1,010 font names. Only one, `MyriadPro-Semibold` on an MBMG sheet, has "bold" in its name without "Bold", and its one inked span carries the bold flag, so both checks agree there. The cache doesn't record which sheets are KGS's. The KGS test sheets use Times-Bold, which both checks accept.

## Tests

| Code | Tests now |
|---|---|
| `write_map_units` | 4 in `test_extract_pdf_dmu.py` (618, 2959, 2992 for NUL bytes, 3876 for `member`) |
| `csd_units.write_units` | 1 (`test_csd_units.py:504`) |
| `vgs_legend.write_rows` | **none**; add one with the same fake connection, covering the kerning-split replacement |
| `write_review_queue` | 1 (`test_extract_pdf_dmu.py:302`); add a case with `json_fields=("bbox", "paragraphs")` |

Add a NUL-byte test for a csd row.

Done:

- `test_csd_units.py`: `test_write_units_drops_nul_bytes`, and `test_review_queue_writes_bbox_and_paragraphs_as_json` (csd's own rows and arguments; a field left out of `json_fields` would be written as "" instead of `null`).
- `test_vgs_legend.py`: `test_write_rows_replaces_kerning_split_text_and_keeps_other_sources`, with a NUL byte in one row.
- `test_kgs_legend.py`: `test_is_bold` (the name in any case, or the bold flag).
- The existing `write_map_units` tests pass unchanged, including the check that its upsert keeps the `extractor IS NULL` guard.

## Done when

- `grep -rn 'INSERT INTO map_unit' rocktalk/descriptions` finds only `extract_pdf_dmu.py`. ✓
- `grep -rn 'REVIEW_THRESHOLD = ' rocktalk/descriptions` finds one definition. ✓
