# Michigan Geological Survey (#39)

23 NGMDB records (22 Michigan GS, 1 Michigan Geological and Land Management Division). Probed 2026-11-17 and 2026-11-19.

**Result (live DB, 2026-11-19):**
- **Files:** 20 of 23 records have downloaded files.
- **GeMS:** 7 records have GeMS databases, ingested at 100% of unit codes matched and described.
- **Quads with GIS:** 9 quads have GIS from MGS map packages. Their descriptions come from the map sheet, checked against the polygons' codes (archetype B). 7 are at 100% of codes described and 2 are at 8/9; the misses are below.
- **PDF only:** the other 4 records (Kent, Van Buren and Barry counties, and Kent County 2000) have unit lists extracted from their map sheets.
- **Statuses:** the last 3 records have an explicit status with a reason: 1 `paywalled` and 2 `no_link`.

## Findings beyond the issue
- **All 6 ArcGIS links are PDF items**, the Hub document `596ede47…` (Kalamazoo) included. `ArcGISItemResolver` turns each into a canonical `www.arcgis.com/sharing/rest/content/items/<id>/data` URL.
- **The WMU ArcGIS org (`vFQXQuqACTPxa4Yc`) also hosts GeMS databases** that NGMDB doesn't link. They are STATEMAP submittal zips (file geodatabase or shapefile, matched by the series number in the item description) for Allegan, Ottawa, Edwardsburg, Kalamazoo, Cass, St. Joseph and Muskegon. These 7 records move from PDF-only (archetype C) to GeMS (archetype A, #4).
- The same org also has PDFs for **Allegan, Cass and St. Joseph**, which have no NGMDB link or only a homepage link, plus technical reports.
- **MGS publishes its own index of what it has released:** the mapping-status layers `MGSMappingStatusQuads2` and `MGSMappingStatusCounties2` (in the same org, behind the "STATEMAP Mapping Status" app). Each row carries the NGMDB id (`NGDMB_pubID`) and URLs for the map (`SG_URL`), report (`SG_report_URL`), GIS (`SG_GISp_URL`) and store page. They show:
  - **Kent County 2000 (109558) is free:** `esrs.wmich.edu/…/county/SurfaceGeology/KentCountySG.pdf`. NGMDB links only the store, so the record went from `paywalled` to downloaded. Its title block matches (Larson, Linker and Kincare, 2000, 1:100,000).
  - **9 quads have a GIS download NGMDB doesn't link:** Adamsville, Battle Creek, Banfield, Colon, Delton, Duck Lake, Leonidas, Nashville and Orangeville, at `esrs…/quad/<Name>Quad.zip`. Each zip holds one ArcGIS **map package (`.mpk`, a 7-Zip archive)**, 104 MB to 3.6 GB (Adamsville). The ingester opens these since #28, so they are curated and ingested. Each package holds the quad's file geodatabase twice (`v10/`, `v10x/`) next to a DEM and reference layers. The unit codes are in a column named `UNIT`, `Unit`, `Units`, `Lithology` or, on Duck Lake, `MAP_UNIT`.
  - `esrs…/quad/TwinLakesQuad.pdf` exists, but it is the 2001 **Van Buren County** glacial terrain map of that quad (NGMDB 117336), **not** 117213 (SGM-19-09, Cass County portion).
  - The layer gives Duck Lake's NGMDB id (117225) to a Mottville row as well. That looks like a data-entry slip, so it was ignored.
- The largest file is the 3.6 GB Adamsville map package; the largest PDF is 112 MB (`NashvilleQuad.pdf`), not ~55 MB.
- Two quad packages needed ingester fixes:
  - **Colon** also ships a world MGRS grid (`Colon_MGRSREgion`, 40,935 polygons), which outranked the geology `Colon_Litho` on polygon count. MGRS grids are now reference layers, and `litho` counts as a geology name.
  - **Duck Lake**'s `SurficialUnits` matched the Vermont family, which took its mostly blank `UNIT` column. That layer is a soils (SSURGO) overlay, and its legend codes are in `MAP_UNIT`, which the family now prefers. No Vermont release has that column.
- The unit-column tagger now also tries `Units`, and `Lithology` when its values are repeating codes.
- The TouchNet store moved to `secure.touchnet.com`. The `secure.touchnet.net` URLs NGMDB links return **HTTP 500**, and the `paywalled` rule now matches both hosts.
- `wmich.edu/geologysurvey` redirects to the `mgs.wmich.edu` homepage. `generic_html` would have attached its outreach flyer PDF to St. Joseph County.

Curated links are in `rocktalk/links/curated_links/michigan_gs.csv`, with evidence for each row. Apply them with `add_curated_links.py` before running `resolve_links.py`. Hand-researched statuses are in `rocktalk/links/triage_manual.csv`.

## Per-record outcome
| NGMDB id | Record | Series | Files / status | Units in `map_unit` |
|---|---|---|---|---|
| 117317 | Colon quad | SGM-19-02 | PDF (esrs) + **GIS map package** (curated) | 7/7 codes described (PDF) |
| 117227 | Leonidas quad | SGM-19-03 | PDF (esrs) + **GIS map package** (curated) | 7/7 (PDF) |
| 117225 | Duck Lake quad | SGM-16-01 | PDF (esrs) + **GIS map package** (curated) | 6/6 (PDF) |
| 117237 | Banfield quad | SGM-10-02 | PDF (esrs) + **GIS map package** (curated) | 6/6 (PDF) |
| 117226 | Battle Creek quad | SGM-12-02 | PDF (esrs) + **GIS map package** (curated) | 8/9 (PDF; one polygon is coded `Qt`, which the legend lacks) |
| 117239 | Delton quad | SGM-10-01 | PDF (esrs) + **GIS map package** (curated) | 6/6 (PDF) |
| 117238 | Orangeville quad | — | PDF (esrs) + **GIS map package** (curated) | 8/9 (PDF; `Ql` has no description on the sheet) |
| 117210 | Adamsville quad | SGM-19-08 | PDF (esrs) + **GIS map package** (curated, 3.6 GB) | 6/6 (PDF) |
| 117236 | Nashville quad | — | PDF (esrs, 112 MB) + **GIS map package** (curated) | 10/10 (PDF) |
| 114024 | Edwardsburg quad | SGM-20-03 | PDF (esrs) + **GeMS FGDB** (curated) | GeMS, 7/7 codes described |
| 118898 | Muskegon County | SGM-25-01 | PDF (AGOL) + **GeMS FGDB** (curated) | GeMS, 26/26 |
| 118899 | Kent County | SGM-25-02 | PDF (AGOL) | 29 (PDF) |
| 118909 | Van Buren County | SGM-25-03 | PDF (AGOL) | 18 (PDF) |
| 118912 | Barry County | SGM-25-04 | PDF (AGOL) | 21 (PDF) |
| 115255 | Ottawa County | SGM-22-01 | PDF (AGOL) + **GeMS shapefile** + tech report (curated) | GeMS, 19/19 |
| 116379 | Kalamazoo County | SGM-24-02 | PDF (Hub/AGOL) + **GeMS FGDB** + tech report (curated) | GeMS, 24/24 |
| 115256 | Allegan County | SGM-23-01 | no NGMDB link → PDF + **GeMS shapefile** + tech report (curated) | GeMS, 28/28 |
| 118093 | Cass County | SGM-24-03 | no NGMDB link → PDF + **GeMS FGDB** (curated) | GeMS, 18/18 |
| 116276 | St. Joseph County | SGM-24-01 | homepage link `skipped` (`needs_catalog_match`) → PDF + **GeMS FGDB** + tech report (curated) | GeMS, 16/16 |
| 109558 | Kent County (2000) | — | store link `skipped` → **free PDF** (curated, from the MGS status layer) | 24 (PDF) |
| 111488 | Charlotte/Chester/Hoytville/Needmore quads | SGM-21-01 | `paywalled` (TouchNet store; the status layer lists no free file) | — |
| 117211 | Niles East quad (Cass portions) | SGM-19-01 | `no_link` (manual): the status layer lists no file or store page | — (inside Cass County, 118093) |
| 117213 | Twin Lakes quad (Cass portion) | SGM-19-09 | `no_link` (manual): only a store page also listed for the 2001 map | — (inside Cass County, 118093) |

## PDF unit descriptions (#6)
Michigan sheets set each unit as a bold name ending in a period ("**Peat and Muck.** Isolated, …"), with its box label centred on the entry. Some sheets vary that layout:
- several boxes share one description (Qt1–Qt3);
- some sheets have no unit names (Orangeville);
- Kent County 2000 uses caps `NAME:` heads in a three-column grid.

Before this work the extractor found 0–5 units on most of the sheets. `extract_pdf_dmu.py` now handles these layouts (rules are in its docstring) and finds 159 units on the 13 sheets with no GeMS database, with page and bbox in `source_locator`. Shared boxes go to `review/pdf_dmu_queue.csv`.

On the 9 quads with GIS, the extractor was re-run with the polygons' codes as its code list. It matched every polygon code that has a legend entry, with the same names and descriptions as the run without codes, and those rows are now `verified`. Legend units with no polygons keep their unverified rows: Duck Lake's esker `Qe` (a line), and a `Qds` on Leonidas and on Colon that only `Qds1` polygons stand for.

**Hand-checked against the rendered legends** (`tests/test_extract_pdf_dmu.py::test_acceptance_michigan`, opt-in): Barry 21/21, Kent 29/29 and Orangeville 8/8 match code, name and description exactly. Orangeville's ninth box (`Ql`) has no description on the sheet. Kent County 2000 gives 24 of 26. It misses `Qtmsm`, whose five-word description is under the six-word minimum, and `Qoml`, whose label lines up with no other label (the column check that keeps map-face labels out).

## Running it for these records only
`download_worker.py` and `ingest_features.py` take `--ngmdb-id ID …`. `extract_pdf_dmu.py --dataset-id` and `harmonize_units.py run --dataset-id` work per dataset.

```
uv run python rocktalk/links/add_curated_links.py && uv run python rocktalk/links/resolve_links.py
uv run python rocktalk/ingest/download_worker.py --ngmdb-id 109558 111488 114024 …
uv run python rocktalk/ingest/ingest_features.py --ngmdb-id 114024 115255 115256 116276 116379 118093 118898 \
    117210 117225 117226 117227 117236 117237 117238 117239 117317 --timeout 1800
uv run python rocktalk/ingest/tag_unit_columns.py --dataset <id> …    # the 9 quads
uv run python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id <id>      # each dataset with no GeMS DMU
uv run python rocktalk/links/triage_status.py load-manual && uv run python rocktalk/links/triage_status.py rollup
```

## Not done here
- Battle Creek's one `Qt` polygon has no legend entry (the sheet has only `Qt1`). That is MGS's data, not an extraction miss.
- Ages for Barry's right-hand legend column: the sheet prints no age heading there.
- If a curated URL and an NGMDB link resolve to the same item, the second destination page gets no `filereference`, because `filereference.url` is unique. The Michigan CSV avoids this by only adding items NGMDB doesn't link.
