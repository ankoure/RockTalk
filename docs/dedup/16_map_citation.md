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

- [ ] One `publication_year`.
- [ ] `outputs.citation` takes a mapping or a `SourceMap`, and `url=`.
- [ ] `tile_schema.citation` → it. `build_dataset.citation` passes its row directly.
- [ ] `DATASET_KEYS` from `DATASET_INFO_KEYS`.

## Tests

`tests/test_report_outputs.py`, `tests/test_tile_schema.py`, `tests/test_nlp_dataset.py` (the row's citation).

## Done when

`grep -rn '1\[6-9\]\\\\d\\\\d' rocktalk` finds one year regex, and `grep -rn 'def citation' rocktalk` finds one formatter and thin callers.
