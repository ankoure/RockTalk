# Source: Indiana DNR aquifer-system maps (issue #21)

90 NGMDB records, all titled "Unconsolidated aquifer systems of <County> County, Indiana", all linking `www.in.gov`. Probed 2026-11-17; descriptions read 2026-12-05.

These are hydrostratigraphic units (aquifer systems), not geologic map units. They are in scope (decided 2026-11-17), and their `map_unit` rows carry `unit_kind = 'hydrostratigraphic'` so a search can include or leave them out.

## Downloads

`IndianaDnrCatalogResolver` (PR #71, `rocktalk/rocktalk/resolvers/indiana_dnr.py`) owns every link into the catalog tree. 47 records link per-county pages that return 404 and 43 link the shared catalog page; both are matched to the county's entry on that page by the county in the record's title.

Live DB: 90 of 90 records matched (`method = title`), 270 files downloaded (per county: the shapefile zip, the map PDF and the "Additional Text" PDF), 90 datasets ingested.

## Geometry and unit columns (#4, #5)

Each zip holds `UNC_AQSYS_<County>_CO_IN.shp` and `BED_AQSYS_…` with base layers (roads, PLSS, streams). The ingester picks the `UNC_AQSYS` layer (#87). Its polygons name their system in `AQ_SYSTEM` (also spelt `AQ_SYSTEMS`, `AQ_SYTEMS`, `AQUIFER_SY`), and most also number it in `NUM`.

| Datasets | Unit column | Why |
|---|---|---|
| 67 | `NUM` | The county's FGDC metadata documents `NUM` as an enumerated domain |
| 22 | the name column | No FGDC domain |
| 1 (Lake) | none | The layer has only geometry and ID fields |

The FGDC domain gives each number its system's name and nothing else. The ingester stored that name as the *description* of an `fgdc_metadata` row, so the 73.8% "described" figure reported on #21 on 2026-11-20 counted names, not descriptions.

No detection family was added: the layers differ only in the spelling of the name column, and the tagger (#155) already picks the right column for each.

## Descriptions (#6): `rocktalk/descriptions/indiana_aqsys.py`

The "Additional Text" PDF is a few letter-size pages with a text layer. A bold line is a heading (`<Name> Aquifer System` or `… Aquifer Subsystem`), and the paragraphs under it describe that system: extent, thickness, well depths and yields, susceptibility to contamination.

A unit is a code with its names: the polygons' own `AQ_SYSTEM` value, then the FGDC name of its `NUM`. The two can differ (Warrick's metadata calls 0 "Dissected Till and Residuum"; its polygons and its text say "Unglaciated Southern Hills and Lowlands"), and five counties' metadata leaves numbers unnamed. Each name is matched to a heading:

| Match | Rule | Confidence | Units (dry run) |
|---|---|---|---|
| `heading` | The same words, ignoring "Aquifer" and "System" (not "Subsystem"); 0.05 less in another order | 0.95 | 439 |
| `base` | The same once a parenthesised qualifier is set aside: "Bluffton Complex (over buried valley with some potential)" takes the text of "Bluffton Complex Aquifer System" | 0.8 | 60 |
| `combined` | One of the names in a heading that names several ("Wabash River and Tributaries Outwash Aquifer System / White River and Tributaries Outwash System") | 0.85 | 24 |
| `fuzzy` | One word misspelt, cut short by the DBF field, or left out | 0.6 | 7 |

A system is never matched to its subsystem, and one river's outwash never to another's.

Rows are `pdf_text`, with the system's name, the full text of its section, and a `source_locator` of `{"extractor": "indiana_aqsys", "filereference_id", "page", "bbox", "heading", "match"}` (the heading's page and box, in PDF points). The 7 `fuzzy` rows score under the 0.7 review threshold and go to `review/pdf_dmu_queue.csv`.

### Results (dry run against the live DB, 2026-12-05)

- **Codes described: 530 of 535 (99.1%)**, up from 0 with real text.
- **Datasets at ≥90%: 84 of 90.** 5 have one unit the text gives no heading, and Lake has no unit column.
- Descriptions are 611 to 3,652 characters, median 1,411.

The 7 `fuzzy` matches, all checked by eye and all right:

| County | Polygon name | Heading |
|---|---|---|
| Huntington | Bluffton Tlll Subsystem | Bluffton Till Aquifer Subsystem |
| Huntington | Till Veener | Till Veneer Aquifer System |
| LaGrange | St. Joseph and Tributary Valley | St. Joseph Aquifer System and Tributary Valleys |
| Orange | Alluvial, Lacustrine, and Backwater Depo | Alluvial, Lacustrine, and Backwater Deposits Aquifer System |
| Putnam | Dissected Till and Residiuum / Till Veneer | Dissected Till and Residuum / Till Veneer Aquifer System |
| Warrick | Ohio River and Outwash | Ohio River Outwash Aquifer System |
| Warrick | Ohio River and Outwash Subsystem | Ohio River Outwash Aquifer Subsystem |

Not described:

| County | Unit | Why |
|---|---|---|
| Elkhart (`NUM` 51), St. Joseph | St. Joseph Aquifer System | The only heading is "St. Joseph Aquifer System and Tributary Valleys", which is another unit of the same layer |
| Jasper | Kankakee/Warsaw Till Subsystem | The text describes a "Kankakee / Iroquois Till Aquifer Subsystem"; the names disagree |
| LaGrange | Howe Outwash Aquifer Subsystem | The text describes only the Howe Outwash Aquifer System |
| Starke | Maxinkuckee Moraine | No heading |
| Lake (5 polygons) | all | No attribute says which polygon is which system. The text has five headings (Calumet, Kankakee, Lacustrine Plain, Valparaiso Moraine, Valparaiso Outwash Apron), so a hand join against the map PDF would be possible |

Headings no unit uses: "Coal Mine Spoil Aquifer System" in several counties (their layers have no such polygons), and the closing "Registered Significant Ground-Water Withdrawal Facilities" and "Map Use and Disclaimer Statement".

## `unit_kind`

- `indiana_aqsys.py` sets `unit_kind = 'hydrostratigraphic'` on every `map_unit` row of the datasets it writes, the `fgdc_metadata` rows included. It also moves those rows' name from `description` to `name`: `map_unit_best` prefers a described row of a better-ranked source, so the name would otherwise hide the text.
- The ingester now sets it too (`detect_schema.unit_kind`, from the polygon layer's name: `aqsys`, `aquifer`, `hydrostrat`), so a re-ingest keeps the tag. A re-ingest does put the FGDC name back in `description`; run `indiana_aqsys.py` again after one.

## Acceptance

| Criterion | Status |
|---|---|
| 100% of records reach a downloaded file | 90 of 90 |
| ≥90% unit-code join coverage with descriptions | 530 of 535 codes (99.1%); 84 of 90 datasets at ≥90% |
| Every `map_unit` row has `description_source` and `source_locator` | Yes: `fgdc_metadata` rows (path, attribute, row) and `pdf_text` rows (page, bbox) |

## Live DB (applied 2026-12-05)

- `indiana_aqsys.py --all` wrote 530 `pdf_text` rows on 89 datasets, the same rows as the dry run. Lake was skipped (`no_unit_column`).
- 396 `fgdc_metadata` rows had their name moved from `description` to `name`.
- 940 rows are tagged `hydrostratigraphic`: the 410 FGDC rows and the 530 new ones.
- The 7 `fuzzy` rows were queued for review.
- `unit_join_coverage` for the 89 datasets with a unit column: 535 codes, 531 matched, **530 described (99.1%)**; 84 datasets at ≥90%. Before: 407 matched, 395 "described" by a name.

## Running it against the database

1. `uv run python rocktalk/descriptions/indiana_aqsys.py --all --dry-run --out report.json` reads the feature parquets and text PDFs (through the S3 cache, a few MB) and writes nothing.
2. `uv run python rocktalk/descriptions/indiana_aqsys.py --all` writes the rows. It replaces its own rows, so it can be run again.
3. `uv run python rocktalk/units/unit_coverage.py --refresh`, then the harmoniser and grouping steps that follow any new descriptions.
