# Source: Kansas Geological Survey (issue #32)

36 NGMDB records, all linking `www.kgs.ku.edu`. Probed 2026-11-17 to 2026-11-19.

## Downloads

`KgsResolver` (PR #59, `rocktalk/rocktalk/resolvers/kgs.py`) resolves 35 of 36 records. The live DB has 61 KGS files downloaded. The other record is `113621` (Bulletin 37, Stanton County, 1941): its directory is an empty listing, and it has `record_status` `no_files`.

| Records | What NGMDB links | Files |
|---|---|---|
| 18 | 2023 preliminary quadrangle OFRs (`Publications/OFR/2023/KsGS_OFR_2023-NN_<Quad>.pdf`) | the sheet PDF |
| 5 | County / state map pages: M-29 Phillips, M-102 Osborne, M-118 Kansas, M-126 Miami, M-127 Lincoln | the sheet PDF |
| 12 | Bulletin pages (`General/Geology/<County>/index.html`) | plates, and the full `BullNN.pdf` where KGS has one (Barton, Miami, Reno, Scott, Thomas) |
| 1 | Bulletin 37 | none |

## Vector data (#9)

The issue said "no GIS seen". There is GIS for nearly every record, though not all of it can be fetched:

| Source | Covers | Status |
|---|---|---|
| **DASC historical county geology** (`dasc.blob.core.windows.net/public/webdata/catalog/landcover_geology_soils/historical_geology_county/shp/<County>.zip`) | The 12 bulletins, plus Stanton (Bulletin 37) | Linked in `rocktalk/links/curated_links/kansas_gs.csv`. KGS digitized these in 2007 from the 1:126,720 county maps. Each zip's `metadata.txt` dates the source map, and the dates match the plates: Meade, Seward and Stanton 1940, Grant/Haskell/Stevens 1941, Thomas 1943, Scott 1947, Lane 1948, Sherman 1949, Barton 1950, Reno 1956, Sumner 1957, Franklin and Miami 1963. The plate legends read back the shapefile's unit codes (see below). Each zip has `<xx>_geol.shp` (polygons, EPSG:4269), with the unit code in `Areal_Geol` (`Areal_Geog` for Scott and Thomas) and the name in `Name`. There are no descriptions. |
| KGS ArcGIS Online, `statewide_geology` FeatureServer (NCGMP09) | M-118 (`86375`) | Linked in `kansas_gs.csv` (2026-12-05) and ingested on the live DB (2026-12-07): layer 0 `KS_MapUnitsPolys` (3,385 polygons) and table 4 `KS_DescriptionOfMapUnits` (30 units, all described). See "M-118 from the feature service" below. |
| KGS ArcGIS Online, `Preliminary_STATEMAP_Geology` FeatureServer | Not the 18 OFR quads | Not linked. An earlier version of this page said layer 1 "geologic units" holds polygons for all 18 quads. It doesn't (checked 2026-12-05): its 4,014 polygons are the 36 "Past Mapping" quads. Layer 4 "Current Mapping" is only the footprints of the 18 quads. 16 of the 18 have no polygon inside them. Conway Springs and Millerton are about 80% covered, by the earlier mapping of those quads, and the unit code is spread over six columns (`Unit`, `Geology`, `revised_Geo`, `Revised_Name`, `Geo`, or none). No vector data was found for the 2023 OFR quads. |
| NGMDB `ngm-bin/gems_download.pl?id=…&pid=<record>` | M-29 Phillips, M-102 Osborne, M-127 Lincoln | GeMS databases listed on KGS's NCGMP09 download grid. The link answers 403 "Missing Turnstile token!" and robots.txt disallows `/ngm-bin/`, so it isn't followed (same as Maine in `long_tail_a.md`). |
| DASC detailed surficial geology / NCGMP09 county zips | Other counties | None of our records. |

KGS's "Detailed Surficial Geology NCGMP09-GeMS Download Grid" service lists one download link per county. On 2026-12-05 the links for Phillips, Osborne and Lincoln were still the NGMDB ones above, and Miami had none.

Notes on the DASC links:
- **Bulletin 61** (`113243`) covers Grant, Haskell and Stevens counties, so all three zips are linked. The ingester picks one polygon layer per dataset, so only one county is ingested.
- **Bulletin 88** (`113241`, Barton and Stafford): DASC has no Stafford file.
- **Bulletin 37** (`113621`): its own files are gone, so the Stanton zip can't be checked against the plate. Linking it moves the record from `no_files` to downloaded, with geometry but no descriptions.
- The shapefiles store the Pennsylvanian symbol as byte `0x99` (`\x99dl` = IPdl). `unit_codes` now maps it, and its cp1252 reading `™`, to `IP`.
- `tag_unit_columns.py` now has `areal_geol`/`areal_geog` in its code tier, so the unit column is tagged like any other.

## Records with no vector data (#301)

21 records have only a sheet PDF. `record_triage` counts each as `downloaded` because of the PDF. Every triage status is a reason a record has *no* file, and a manual `record_status` row would replace `downloaded` in `record_triage`, so triage has no row for them. This section records why each has no vector data.

| NGMDB | Record | Unit list (live DB) | Why no vector data |
|---|---|---|---|
| `40502` | M-29 Phillips Co. | none: the text is drawn as outlines | GeMS database only at NGMDB `gems_download.pl?id=2540&pid=40502` (Turnstile, robots.txt) |
| `81172` | M-102 Osborne Co. | 12, names only | GeMS only at `gems_download.pl?id=2549&pid=81172`. KGS's grid links it; NGMDB's fact page doesn't. |
| `116087` | M-127 Lincoln Co. | 10, described | GeMS only at `gems_download.pl?id=2455&pid=116087` |
| 18 OFRs, below | 2023 preliminary quadrangle maps | names only, 89 in all | No GIS published, as far as we can find (checks below) |

The 18 OFRs. Each is `Publications/OFR/2023/KsGS_OFR_2023-NN_<Quad>.pdf`:

| NGMDB | OFR | Quadrangle (county mapped) | Units |
|---|---|---|---|
| `114916` | 2023-28 | Zyba (Sedgwick) | 5 |
| `114917` | 2023-23 | Belle Plaine (Sedgwick) | 3 |
| `114918` | 2023-24 | Conway Springs (Sedgwick) | 3 |
| `114919` | 2023-25 | Millerton (Sedgwick) | 5 |
| `114920` | 2023-26 | Mulvane (Sedgwick) | 3 |
| `114921` | 2023-27 | Rose Hill (Sedgwick) | 4 |
| `115112` | 2023-29 | Rome (Sumner) | 4 |
| `115113` | 2023-30 | South Haven NE (Sumner) | 4 |
| `115114` | 2023-31 | Cambridge (Cowley) | 7 |
| `115115` | 2023-32 | Cambridge NW (Cowley) | 8 |
| `115116` | 2023-33 | Dexter (Cowley) | 7 |
| `115117` | 2023-37 | Corwin (Harper) | 5 |
| `115118` | 2023-38 | Crisfield (Harper) | 5 |
| `115119` | 2023-39 | Zenda (Harper) | 1 |
| `115120` | 2023-40 | Zenda SE (Harper) | 6 |
| `115185` | 2023-34 | Elkader (Logan) | 6 |
| `115186` | 2023-35 | Lake Scott (Logan) | 6 |
| `115233` | 2023-36 | Russell Springs NE (Logan) | 7 |

### Checks (2026-12-05, repeated 2026-12-07)

- **KGS's `Publications/OFR/2023/` directory listing** has only PDFs.
- **`Preliminary_STATEMAP_Geology`** is unchanged: 4,014 polygons in layer 1 (the 36 earlier quads) and 18 footprints in layer 4. See "Vector data" above.
- **KGS's ArcGIS Online organization** (`ZOdjAzAQ2B0f85zi`, which is all of KU, 3,276 public items) has no file geodatabase, shapefile or feature service for the quads, or for the three counties' GeMS. A search for the quad names finds only `Dexter_Cowley` and `Dexter_Cowley_Lidar` (2025-03-12). Both are cached tile services of the Dexter quad (`115116`): image tiles with no features. KGS's three `REGIONAL_GEOLOGY` file geodatabases hold subsurface tops and isopachs.
- **DASC** (`dasc.blob.core.windows.net/public`; the container listing needs an `x-ms-version` header):
  - `detailed_surficial_geology_NCGMP09-GeMS/` has 7 counties: EL, FI, GE, MR, PN, SA and SN.
  - `detailed_surficial_geology/24k_geology/` has 18. None of these 25 is a county of ours (SG, SU, CL, HP and LG for the OFRs; PL, OB and LC for the county maps).
  - `historical_geology_county/` has Sumner, Cowley, Harper, Logan and Lincoln. Their metadata date them 2007, digitized from older county maps at 1:95,040 to 1:130,000. They predate the 2023 mapping and M-127, so they aren't linked to these records.
- **The NCGMP09-GeMS download grid** (item edited 2026-12-01): Phillips, Osborne and Lincoln still link `gems_download.pl`. Sedgwick, Sumner, Cowley, Harper and Logan have no link. The older `Detailed_Surficial_Geology_Download_Grid` has no link for any of the eight.
- **The grid's `Metadata_Link`s** are FGDC files on `maps.kgs.ku.edu`. They name DASC (`dasc@ku.edu`) as the distributor and `hub.kansasgis.org` as an online link. M-102's says "Downloadable data", format GDB. DASC's container has no such file, and no ArcGIS Online item matches. `maps.kgs.ku.edu`'s robots.txt disallows all paths, so don't crawl or link it. On 2026-12-07 the three metadata files were fetched once, by hand, before that was noticed.

To re-check, when KGS or the NGMDB answers (see `docs/permission_requests.md`, "Data requests") or in June 2027:

```sh
S=https://services2.arcgis.com/ZOdjAzAQ2B0f85zi/arcgis/rest/services
# grid links for the three county maps and the five OFR counties
curl -s "$S/Detailed_Surficial_Geology_NCGMP09_Download_Grid/FeatureServer/0/query?where=CO_ABBR+IN+(%27PL%27,%27OB%27,%27LC%27,%27SG%27,%27SU%27,%27CL%27,%27HP%27,%27LG%27)&outFields=NAME,DwnldLink&returnGeometry=false&f=json"
# STATEMAP polygons (4,014 on 2026-12-07)
curl -s "$S/Preliminary_STATEMAP_Geology/FeatureServer/1/query?where=1%3D1&returnCountOnly=true&f=json"
# DASC geology files
curl -s -H 'x-ms-version: 2021-08-06' 'https://dasc.blob.core.windows.net/public?restype=container&comp=list&prefix=webdata/catalog/landcover_geology_soils/'
# anything but PDFs in the OFR directory (no output = none)
curl -s https://www.kgs.ku.edu/Publications/OFR/2023/ | grep -o 'href="[^"]*"' | grep -v -i -e '\.pdf"' -e '"?C=' -e '"/Publications/OFR/"'
```

## Unit descriptions (#6): `rocktalk/descriptions/kgs_legend.py`

The generic extractor reads almost nothing on these sheets (M-126: 3 units, OFR quads: 0). `kgs_legend.py` reads them by layout:
- **Where:** the legend region of each sheet is listed in `LEGENDS` (page fractions, located by hand). The OFR quad template is found by its "GEOLOGIC UNITS" heading.
- **Words:** from the text layer, or from Tesseract run on the region only.
  - Scans are binarised so codes on grey boxes read, and 150–200 dpi scans are upsampled 2×.
  - Some KGS PDFs have a broken width table: PyMuPDF invents spaces after `h`/`w` and drops real ones ("Undifferentia teda llu viu m"). When a region shows this, its spacing is rebuilt from glyph positions.
- **Fonts:** GeoAgeKGS `¨` and ACannotation `Ä` are the Pennsylvanian symbol.

| Layout | Sheets | Reads |
|---|---|---|
| `stack`: code box, name, description, top to bottom | M-127; bulletin plates (Scott, Meade, Seward, Grant, Lane, Sherman, Reno, Sumner, Thomas, Barton) | code, name, description |
| `beside`: code box with the name or `Name—description` beside it | OFR quads (names only), M-126 (two DMU columns), M-118 (`code name` rows, formation lists) | code, name, description, age heading |
| `table`: stratigraphic column, code cell plus member/formation cells | M-126 (merged with its DMU), M-102 | names only |
| `names`: each feature unit's name looked up in the column | Franklin, Miami plates (their code boxes don't OCR) | names only |

**On scans:** dark or patterned boxes hide the codes. Each text block after a gap is taken as one unit, and when its box label isn't readable, the code comes from the DASC shapefile by name. Abbreviations are expanded (Ls, Sh, Fm…) and OCR misspellings are tolerated ("Ogalicla formation" → `To`). This needs the dataset's features ingested and `unit_column` set. Without them, only the units whose box label OCR read get a row (Scott: 3 of 6).

### Results (local run on the downloaded files, 2026-11-19)

Bulletin rows are checked against the DASC shapefile codes ("verified").

| NGMDB | Sheet | File | Layout | Source | Units | Described | Verified |
|---|---|---|---|---|---|---|---|
| `40502` | M-29 Phillips Co. | `County/nop/pl/gifs/M29_PhillipsGeology_1993.pdf` | — | — | 0 | 0 | — |
| `81172` | M-102 Osborne Co. | `County/nop/M102_OsborneGeology_2006.pdf` | table | pdf_text | 12 | 0 | — |
| `86375` | M-118 Surficial geology of Kansas | `gifs/M118_StatewideGeology_2008_300dpi.pdf` | beside | pdf_text | 30 | 0 | — |
| `113215` | M-126 Miami Co. | `County/klm/M-126-Miami_2022.pdf` | beside, table | pdf_text | 11 | 11 | — |
| `116087` | M-127 Lincoln Co. | `County/klm/lc/KsGS_M-127_LincolnCo_150dpi.pdf` | stack | pdf_text | 10 | 10 | — |
| `113225` | Bull. 66 Scott | `Scott/gifs/plate1.pdf` | stack | pdf_ocr | 6 | 6 | 6/6 |
| `113226` | Bull. 151 Sumner | `Sumner/gifs/plate1.pdf` | stack | pdf_ocr | 5 | 1 | 5/5 |
| `113227` | Bull. 181 Miami | `Miami/gifs/plate1.pdf` | names | pdf_ocr | 9 | 0 | 9/9 |
| `113230` | Bull. 93 Lane | `Lane/gifs/lane_plate1.pdf` | stack | pdf_ocr | 7 | 7 | 7/7 |
| `113231` | Bull. 105 Sherman | `Sherman/gifs/sherman_plate1.pdf` | stack | pdf_ocr | 4 | 4 | 4/4 |
| `113232` | Bull. 45 Meade | `Meade/gifs/plate1.pdf` | stack | pdf_ocr | 8 | 8 | 8/8 |
| `113233` | Bull. 59 Thomas | `Thomas/gifs/plate1.pdf` | stack | pdf_ocr | 3 | 3 | 3/3 |
| `113234` | Bull. 69 Seward | `Seward/gifs/plate1.pdf` | stack | pdf_ocr | 5 | 5 | 5/5 |
| `113236` | Bull. 163 Franklin | `Franklin/gifs/franklin_plate1.pdf` | names | pdf_ocr | 14 | 0 | 14/14 |
| `113237` | Bull. 120 Reno | `Reno/gifs/plate1.pdf` | stack | pdf_ocr | 5 | 5 | 5/5 |
| `113241` | Bull. 88 Barton & Stafford | `Barton/gifs/plate1.pdf` | stack | pdf_ocr | 9 | 9 | 9/9 |
| `113243` | Bull. 61 Grant, Haskell & Stevens | `Grant/gifs/plate1.pdf` | stack | pdf_ocr | 3 | 3 | 3/3 |
| 18 OFRs | `114916`–`114921`, `115112`–`115120`, `115185`, `115186`, `115233` | `Publications/OFR/2023/KsGS_OFR_2023-*.pdf` | beside | pdf_text | 1–8 each, 89 in all | 0 | — |
| `113621` | Bull. 37 Stanton | (no file) | — | — | 0 | 0 | — |

Acceptance (≥80% of records with a unit list; name-only legends count, because the OFR quads, M-102, M-118 and the strat-column plates print no descriptions):
- **Unit list:** 34 of 35 downloaded records (97%).
- **With descriptions:** 12 (M-126, M-127, 10 bulletins; Sumner has 1 of 5 described).
- **Name-only:** 22.
- **Not read:** M-29 Phillips. Its text is drawn as outlines, so it needs OCR, and the thin light-grey type OCRs too badly to trust. Its GeMS is the NGMDB-gated one above.

Every row has `description_source` (`pdf_text`/`pdf_ocr`) and a `source_locator` of filereference, page and bbox in PDF points.

Rows capped below the 0.7 review threshold, so they land in the review queue:
- **M-118:** its formation lists are split between codes at the midpoint, which the Permian column doesn't follow.
- **`names`-layout plates (Franklin, Miami):** names are pieced from the strat column and can carry neighbouring member names.

Precision, hand-checked against the sheets:
- **M-127** (text layer): 10/10 units. Codes, names and the full descriptions match the sheet word for word.
- **Bulletin 66 plate 1** (OCR): 6/6 units. Names are right, and descriptions are complete with OCR slips ("Ladder (Beaver! creek").
- **OFR 2023-31 Cambridge** (text layer): 7/7 codes and names, ages "Quaternary System Holocene" and "Permian System Leonardian Series".

Known gaps:
- **Reno (local run only):** misses `P` (Permian); the live run finds it.
- **Sumner:** descriptions are too small for a 150 dpi scan.
- **Miami plate:** 9 of 15 units are found by name.
- **OCR text:** keeps letter errors (`ond`, `grovel`).

## Live DB (applied 2026-11-19)

- 15 DASC zips were resolved (`direct_file`) and downloaded (11.8 MB). The 13 datasets were ingested one at a time with a pinned claim, and the tagger set `Areal_Geol`/`Areal_Geog` on all 13 (95 feature codes).
- `kgs_legend.py --all` wrote 231 `map_unit` rows on 34 datasets (152 `pdf_text`, 79 `pdf_ocr`; 73 described). Every row has page and bbox. 53 rows are under the 0.7 review threshold.
- With the database's feature codes, Reno also finds `P` (6/6).
- Unit join coverage, codes matched / described:

  | Datasets | Matched | Described |
  |---|---|---|
  | Barton, Meade, Lane, Reno, Scott, Seward, Sherman, Thomas, Grant/Haskell/Stevens (Stevens layer) | 100% | 100% |
  | Franklin | 93% | names only |
  | Miami plate | 56% | names only |
  | Sumner | 56% | 11% |
  | Stanton | 0% (no legend) | 0% |

- Records: 36/36 have a downloaded file, 34 have a unit list, 12 have descriptions. The triage rollup cleared Bulletin 37's `no_files`.

## M-118 from the feature service (live 2026-12-07)

Code from 2026-12-05 (#297), applied to the live DB on 2026-12-07 (#299). M-118's dataset is `ddac8c17-668d-4979-8a8a-04115024af06`. Before this it was `skipped`, with only the sheet PDF.

- **Problem:** `download_worker` exports each layer and table of a service to its own `arcgis_layer.geojson`. The ingester read the polygons, but with no family, no unit column and no units: the DMU table was a separate file, and nothing in its name said what it was.
- **Fix:** `detect_schema.with_export_unit_table`. When the selected polygons are a layer export with a `MapUnit` column and no family, a geometry-less export of the same service with `MapUnit` and `Description` columns is read as their DMU (`gems_partial`, `description_source = 'gems_dmu'`). Each row's `source_locator` carries the table's layer URL. This applies to any GeMS / NCGMP09 feature service, not only KGS's.
- **Worker path (#299):** the first live run wrote the 30 `gems_dmu` rows with no URL in `source_locator`. The cause was `ingest_sources_budgeted`: it runs the ingest in a child process, and the child saw list indices instead of the `filereference` rows. With no URLs, the pairing took every export for one service, and the table's URL was never recorded. The child now gets each origin's index and URL (`_ChildOrigin`). The pairing test runs both in the parent process and in the child.
- **Pennsylvanian glyph:** the service writes the Pennsylvanian symbol as `¨` (U+00A8): `¨a`, `¨kc`, `¨w` and so on. `unit_codes` maps `¨` to `IP` (#309), so these codes normalise to `IPa`, `IPkc`, `IPw`, the same codes the sheet PDF's legend uses. Before that mapping, NFKC turned `¨` into a space plus a combining diaeresis. The 10 codes then matched no PDF row, and `map_unit_best` served 10 name-only PDF rows beside the 30 `gems_dmu` rows.
- **Result:** 3,385 features, unit column `MapUnit`, family `gems_partial`. 30 of 30 feature codes match. All 30 are described by `gems_dmu` rows whose `source_locator.url` is `.../statewide_geology/FeatureServer/4`.
- **With the PDF rows:** `kgs_legend.py` had already written 30 name-only `pdf_text` rows for M-118, capped below the review threshold. They stay in `map_unit`. `map_unit_best` ranks described rows first, so it serves exactly the 30 `gems_dmu` rows.
- **Harmonised (rules only):** lithology for 29 of 30 units (Douglas Group, `IPd`, gets none) and age for all 30. 19 rows went to the review queue.
  - The 10 Pennsylvanian units have the age text `Carboniferous-Pennsylvanian`, and `M` has `Carboniferous-Mississippian`. The age rules read each as a range from the system to the subsystem.
  - The resulting intervals are 358.9–298.9 Ma, where Pennsylvanian is 323.2–298.9 Ma and Mississippian is 358.9–323.2 Ma.
- **Only layers 0 and 4 are linked.** The service also has contacts (10,762 lines), 14 kimberlite points, a data-sources table and a glossary, which the ingester has no use for.
- **Not used:** `State_Geology_GeMS` ("Surficial Geologic Units (M-118)"), a 2022 update of the state geology. It has one polygon layer and no description table.

How it was applied (from `rocktalk/`):

1. `uv run python links/add_curated_links.py` adds the two links to `86375`.
2. `uv run python links/resolve_links.py --url-regex 'statewide_geology/FeatureServer'`, then `uv run python ingest/download_worker.py --ngmdb-id 86375`. This creates two `arcgis_service` rows: 3,385 polygons and 30 table rows.
3. `uv run python ingest/ingest_features.py --dataset-id ddac8c17-668d-4979-8a8a-04115024af06 --reingest`. A PDF-only dataset is `skipped`, and `--reingest` claims it from any status without leaving it `pending` for other workers. The log says `selected family=gems_partial ... table=arcgis_layer.geojson`.
4. Run `uv run python units/unit_coverage.py --refresh --dataset ddac8c17-668d-4979-8a8a-04115024af06`. Keep the `--dataset`: an unscoped refresh reads every parquet. Then run `uv run python units/harmonize_units.py run --dataset-id ddac8c17-668d-4979-8a8a-04115024af06`.
5. `uv run python units/group_units.py run --dataset-id ddac8c17-668d-4979-8a8a-04115024af06`, then `uv run python units/canonical_units.py run --publisher 'Kansas Geological Survey'` (#220, #221).
   - This rebuilds every KGS group: 11 groups now, with 27 occurrences, where there were 7 groups with 14.
   - M-118 anchors 5 of them, each joined to the county bulletin maps it overlaps whose unit names agree. Dune sand (`Qds`) spans 7 maps. Dakota (`Kd`), Niobrara (`Kn`), Pierre (`Kp`) and loess (`Ql`) span 2 each.
   - Each occurrence is its own text variant, so it keeps its own text and harmonised values.
   - This step ran after the 2026-12-07 tile builds, so those tiles don't have these 5 groups yet. The next build adds them.
6. Rebuild the tiles (`publish/build_tiles.py --upload`) from code that has #309. Without it, the build misses the 10 `¨` codes' units.

Records: 13 of the 35 with a file now have descriptions (M-118 joins the 12 above). 14 have geometry: the 13 DASC counties and M-118.

## Running it against the database

Order matters: the bulletin plates need the DASC features ingested and tagged before `kgs_legend.py` can verify codes by name.

1. `uv run python rocktalk/links/add_curated_links.py` adds the 15 DASC links (13 records).
2. `uv run python rocktalk/links/resolve_links.py`, then `download_worker.py` (`direct_file`).
3. Set the 13 bulletin datasets (status `skipped`) to `pending` in a transaction that checks the count. Then run `ingest_features.py --dataset-id <the 13 ids>` straight away. The dataset queue is shared with other sessions' workers, so the claim must be pinned to these rows.
4. `tag_unit_columns.py --dataset <id>` for each of them (it picks `Areal_Geol`/`Areal_Geog`), then `unit_coverage.py --refresh`.
5. `uv run python rocktalk/descriptions/kgs_legend.py --all --dry-run`, then without `--dry-run`. It writes `map_unit` rows and appends low-confidence rows to `review/pdf_dmu_queue.csv`.
6. `triage_status.py rollup` (Bulletin 37 is no longer `no_files`).
