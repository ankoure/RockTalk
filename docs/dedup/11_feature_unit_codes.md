# Unit codes from feature attributes (cluster 11)

**What we found:** the helper exists; two extractors re-implement it. **Effort:** S. **Payoff:** csd_units matches the unit column whatever its case, and numeric codes read `12`, not `12.0`, everywhere.

## Why

A dataset's polygons carry their unit code in one attribute, named by `dataset.unit_column`. `ingest_features.feature_unit_codes` reads the distinct codes out of the parquet's `attrs` blobs. It matches the column case-insensitively ("a dataset tagged 'LithCode' may store 'LITHCODE'") and turns `12.0` into `12`. Two PDF extractors read the same thing with their own loops and without those rules.

## Where it is

Paths are under `rocktalk/`.

| What | Where | Column match | `12.0` | Also |
|---|---|---|---|---|
| The helper | `ingest/ingest_features.py:365` `feature_unit_codes` (used by `units/unit_coverage.py:247`, `ingest/tag_unit_columns.py:525`) | any case | `12` | normalises, counts, sorts |
| Copy | `descriptions/csd_units.py:1462` `feature_codes` | **exact case** | `12.0` | first-seen order |
| Copy | `descriptions/extract_pdf_dmu.py:5957` `codes_from_attrs` | any case | `12.0` | the unit's name from `NAME_COLUMNS` |

The read before it, "download the parquet, load the `attrs` column", is written three times: `csd_units.py:1467`, `extract_pdf_dmu.py:5935`, `unit_coverage.py:241`.

## Design

Split the helper's inner step out, next to it:

```python
def unit_value(attrs: dict, want: str) -> str | None:
    """The unit code in one feature's attrs: ``want`` (lower-cased) matched
    case-insensitively, a whole float as an integer, stripped; None if blank."""

def feature_attrs(s3, bucket, s3_key, workdir) -> Iterable[dict]:
    """The parquet's attrs, one dict per feature, through the S3 cache."""
```

- `feature_unit_codes` uses `unit_value`.
- `csd_units.feature_codes` becomes `[c["unit_code_raw"] for c in feature_unit_codes(feature_attrs(...), unit_column)]`.
- `extract_pdf_dmu.codes_from_attrs` keeps its loop, because it also needs each feature's name, and takes the code from `unit_value`.

A plain function: the copies differ in data handling, not behaviour.

## Decisions to make first

- **Order in csd_units.** `feature_unit_codes` returns codes sorted; `feature_codes` returns them in first-seen order. `CodeIndex.__init__` uses `setdefault`, so when two raw codes share a normalised code, or two codes share a component, the first one wins. Sorted order makes that choice stable from run to run, which is better, but it can change which raw code a collision keeps.
- **`feature_unit_codes` drops codes `parse_unit_code` rejects** and cuts raw codes at 255 characters. `CodeIndex` drops the same ones itself, so csd loses nothing.
- **`12.0` → `12` in the extractors** changes what a numeric code is matched against. It makes them agree with `feature_unit_codes` rows, which is what the join uses.

## Steps

- [x] `unit_value` (and `code_text`, its value half) in `units/unit_codes.py`; `feature_unit_codes` uses it.
- [x] `feature_attrs` in `ingest/feature_parquet.py`.
- [x] `csd_units.feature_codes` → `feature_attrs` + `feature_unit_codes`.
- [x] `extract_pdf_dmu.codes_from_attrs` → `unit_value`; its read → `feature_attrs`.
- [x] `unit_coverage.refresh_feature_codes` → `feature_attrs`.
- [x] `tag_unit_columns._value` → `code_text`.

### What changed from the design

- **Where the helpers live.** The design put both next to `feature_unit_codes` in `ingest/ingest_features.py`. That module imports geopandas, py7zr and the whole ingester, and the extractors would have had to import it to read one attribute. `unit_value` is in `units/unit_codes.py`, which all three already import and which imports nothing of ours. `feature_attrs` is in `ingest/feature_parquet.py`, the module about the parquet's layout; its callers import it inside the function that reads S3.
- **A third copy of the value rule, `tag_unit_columns._value`** ("a feature's value as feature_unit_codes would store it"). The review missed it. `unit_value` is split so it can share: `code_text(v)` is the value rule (12.0 → '12', stripped, None if blank), and `unit_value(attrs, want)` is the column match plus `code_text`.
- **`feature_attrs` returns dicts** and leaves out a feature whose `attrs` isn't a JSON object. `extract_pdf_dmu` used to raise on one; the other two skipped it.
- **`feature_attrs` removes its download.** `csd_units` used to leave `features.parquet` in its temporary directory until the dataset was done.
- **The decisions above, as taken:**
  - csd_units gets its codes sorted. When two raw codes share a normalised code, `CodeIndex` now keeps the first in sorted order, the same from run to run.
  - csd_units no longer sees codes `parse_unit_code` rejects, which `CodeIndex` dropped anyway, and a raw code is cut at 255 characters.
  - Both extractors read `12.0` as `12`.

### What reads differently now

| Case | `csd_units` | `extract_pdf_dmu` |
|---|---|---|
| The column stored in another case ('LithCode' tagged, 'LITHCODE' stored) | no codes → the dataset's codes | as before |
| A float code, `12.0` | `12.0` → `12` | `12.0` → `12` |
| A code with spaces around it | kept as written → stripped | as before |
| Order of the codes | first seen → sorted | as before |
| `attrs` that isn't a JSON object | as before (skipped) | an error → skipped |

For csd_units the first row is the one that matters: a dataset whose column case differs ran with no code list at all.

### Left as it is

`ingest_features._feature_map_ids` matches a column case-insensitively too, but reads a map id (`_map_key`: trimmed, upper-cased), not a unit code.

## Tests

The existing tests pass unchanged, and the whole suite passes (3622 passed, 58 skipped). Added:

- `tests/test_unit_codes.py`: `test_unit_value_matches_the_column_in_any_case` (seven cases); `test_feature_attrs_reads_the_objects_and_removes_its_download`; `test_every_reader_of_a_parquet_gives_the_same_codes`, where one parquet with the column in another case and a float code gives the same three codes from `csd_units.feature_codes`, `feature_unit_codes` and `codes_from_attrs`.
- `tests/test_extract_pdf_dmu.py`: `test_codes_from_attrs_reads_a_numeric_code_as_feature_unit_codes_does`.

## Done when

- `grep -rn 'read_parquet(local, columns=\["attrs"\])' rocktalk` finds only `feature_attrs`. ✓
- `grep -rn 'v.is_integer()' rocktalk` finds only `code_text`. ✓
