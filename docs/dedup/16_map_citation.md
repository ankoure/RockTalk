# A map's citation (cluster 16)

**What we found:** two formatters of the same reference, with different output. **Effort:** S. **Payoff:** the map popup, the report and the exports cite a map the same way.

## Why

Two copies normally don't justify a helper. This one is user-visible: the same map is cited one way in a report or export and another way in the map's popup.

## Where it is

Paths are under `rocktalk/`.

| What | Where | Used for |
|---|---|---|
| `citation(m: SourceMap) -> str` | `api/outputs.py:511` | reports and exports; `nlp/build_dataset.py:894` wraps a unit row in a `SourceMap` to call it |
| `citation(d: Mapping) -> str \| None` | `publish/tile_schema.py:327` | `datasets.json` beside the tiles, shown in the popup |
| The year in a publication date | `outputs.py:516`, and `units/canonical.py:346` `publication_year` | the same regex |
| A dataset's citation fields | `api/catalog.py:35` `DATASET_INFO_KEYS`, `api/unit_groups.py:193` `DATASET_KEYS` | the second is the first without `id` |

## What's the same, what varies

Both give "Authors, Year, Title: Publisher, Series, scale 1:24,000."

| | `outputs.citation` | `tile_schema.citation` |
|---|---|---|
| Year | the four-digit year found in the date | the date as stored |
| Scale | `scale_text`: `1:24,000` | as stored (`24000` or `1:24,000`) |
| URL | appended | left out |
| No title | "Untitled map" | returns None |
| Whitespace | stripped | runs collapsed |
| Authors' final period ("Joeckel, R.M.") | kept | kept |

## Design

One function, in `api/outputs.py` (publish already imports from `api`, as `units/unit_grouping.py` does):

```python
def citation(m, *, url: bool = True) -> str | None
```

taking anything with the citation fields as attributes or keys. `tile_schema.citation` calls it with `url=False` and keeps returning None for a map without a title. `canonical.publication_year` and `outputs` share one `publication_year`. `DATASET_KEYS = DATASET_INFO_KEYS[1:]`.

One boolean is the limit: if tiles also need a different year or scale, the two are different formats and should stay apart.

## Decisions to make first

- **Which output is right** for the year and the scale. I'd take the API's: a year, and a scale with its `1:`.
- **Is the URL left out of tiles on purpose?** The popup links the source separately, so probably yes; hence the parameter.
- **Tiles must be rebuilt** for popups to change, and `tests/test_tile_schema.py` pins strings.
- **The import direction.** `tile_schema.py` is also read by the web build (`docs/tile_schema.md`); check it may import `api.outputs`, which pulls in `pyarrow` and `duckdb`. If not, move the formatter to a module with no heavy imports (`api/catalog.py` already holds `scale_denominator`).

## Steps

- [x] One `publication_year`, in `api/catalog.py`.
- [x] `catalog.citation` takes a mapping or a `SourceMap`, and `url=`.
- [x] `tile_schema.citation` → it. `build_dataset.citation` passes its row directly.
- [x] `DATASET_KEYS` from `DATASET_INFO_KEYS`.

### What changed from the design

- **The formatter is in `api/catalog.py`, not `api/outputs.py`.** `outputs.py` imports pyarrow and the feature readers; `tile_schema.py` imported nothing heavier than `re`. `catalog.py` already holds `scale_denominator` and `DATASET_INFO_KEYS` ("the citation fields of a dataset"), and `build_tiles.py`, the one importer of `tile_schema`, already imports it. `scale_text` moved with it. `outputs.citation` and `outputs.scale_text` are still importable from `outputs`.
- **`publication_year` left `units/canonical.py`.** `canonical.py` imports nothing from the project (cluster 20 relies on that), and `api` imports nothing from `units`, so the one copy is in `api/catalog.py` and `canonical_units.py`, its caller, imports it from there.
- **The decisions above, as taken:**
  - The year and the scale are the API's: the four-digit year in the date, and the scale as `1:24,000`.
  - Tiles leave the URL out (`url=False`).
  - `tile_schema.citation` still returns None for a map with no title, so `datasets.json` has no `citation` for it; a report says "Untitled map".
- **Where the two cleaned a part differently, one rule:**

  | | Reports before | Tiles before | Now |
  |---|---|---|---|
  | Runs of spaces, line breaks | kept | one space | one space |
  | A stray `,` or `;` at either end of a part | kept | dropped | dropped |
  | A final period on the publisher or series ("Nebraska Geol. Surv.") | kept | dropped | kept |
  | A date with no year in it ("n.d.") | as written | without its final period | as written |

### What reads differently now

| Where | Case | Before | Now |
|---|---|---|---|
| Popup (`datasets.json`) | a date that isn't just a year, `2019-05-01` | `2019-05-01` | `2019` |
| Popup | a scale stored as `24000` or `1:24000` | as stored | `1:24,000` |
| Popup | a publisher or series ending in an abbreviation | its period dropped | kept |
| Report, exports, the NLP dataset's `citation` and `attribution` | a title or author with a line break or doubled space | kept | one space |
| Report, exports, NLP dataset | a part with a stray comma or semicolon at its end | kept | dropped |

**Tiles must be rebuilt** for the popup to change. A map whose date is a bare year and whose scale is `1:24,000` reads the same in both, before and after.

### Left as it is

`ingest_features._year` (`:1380`) has the same year regex, for a map table's date cell (it also takes a `datetime`). `ingest/` imports nothing from `api`, and one regex isn't a reason to start.

## Tests

`tests/test_report_outputs.py`, `tests/test_tile_schema.py` and `tests/test_nlp_dataset.py` pass with their pinned strings unchanged; the whole suite passes (3648 passed, 58 skipped). Added to `tests/test_tile_schema.py`: `test_citation_is_the_reports_without_the_url` (one map, with a full date, a bare scale, a line break in the title and a doubled space, cited by tiles, by `outputs.citation` from a dict and from a `SourceMap`). `tests/test_canonical.py`'s `test_publication_year` reads the function from `api.catalog`.

## Done when

- `grep -rn '1\[6-9\]' rocktalk` finds `api/catalog.py`, and `ingest_features._year`, left above. ✓
- `grep -rn 'def citation' rocktalk` finds one formatter (`api/catalog.py`) and two thin callers (`tile_schema.py`, `build_dataset.py`). ✓
