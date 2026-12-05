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

- [ ] `unit_value` and `feature_attrs` in `ingest/ingest_features.py`; `feature_unit_codes` uses the first.
- [ ] `csd_units.feature_codes` → the helper.
- [ ] `extract_pdf_dmu.codes_from_attrs` → `unit_value`; its read → `feature_attrs`.
- [ ] `unit_coverage.refresh_feature_codes` → `feature_attrs`.

## Tests

`tests/test_csd_units.py`, `tests/test_extract_pdf_dmu.py` (`codes_from_attrs`), `tests/test_ingest_schema.py` (`feature_unit_codes`). Add a csd case with the column in another case and a float code.

## Done when

`grep -rn 'read_parquet(local, columns=\["attrs"\])' rocktalk` finds only `feature_attrs`.
