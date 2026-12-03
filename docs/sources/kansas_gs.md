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
| KGS ArcGIS Online, `statewide_geology` FeatureServer (NCGMP09) | M-118 (`86375`) | `KS_MapUnitsPolys` plus a 30-unit `KS_DescriptionOfMapUnits` with full descriptions. Not linked: the ingester skips `arcgis_service` exports (`DOCUMENT_TYPES`). Follow-up. |
| KGS ArcGIS Online, `Preliminary_STATEMAP_Geology` FeatureServer | The 18 OFR quads (its "Current Mapping" layer is exactly these quads) | Layer 1 "geologic units" holds polygons for all 18 quads in one layer. Not linked, for the same reason. It would also need clipping per quad. |
| NGMDB `ngm-bin/gems_download.pl?id=…&pid=<record>` | M-29 Phillips, M-102 Osborne, M-127 Lincoln | GeMS databases listed on KGS's NCGMP09 download grid. The link answers 403 "Missing Turnstile token!" and robots.txt disallows `/ngm-bin/`, so it isn't followed (same as Maine in `long_tail_a.md`). |
| DASC detailed surficial geology / NCGMP09 county zips | Other counties | None of our records. |

Notes on the DASC links:
- **Bulletin 61** (`113243`) covers Grant, Haskell and Stevens counties, so all three zips are linked. The ingester picks one polygon layer per dataset, so only one county is ingested.
- **Bulletin 88** (`113241`, Barton and Stafford): DASC has no Stafford file.
- **Bulletin 37** (`113621`): its own files are gone, so the Stanton zip can't be checked against the plate. Linking it moves the record from `no_files` to downloaded, with geometry but no descriptions.
- The shapefiles store the Pennsylvanian symbol as byte `0x99` (`\x99dl` = IPdl). `unit_codes` now maps it, and its cp1252 reading `™`, to `IP`.
- `tag_unit_columns.py` now has `areal_geol`/`areal_geog` in its code tier, so the unit column is tagged like any other.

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

## Running it against the database

Order matters: the bulletin plates need the DASC features ingested and tagged before `kgs_legend.py` can verify codes by name.

1. `uv run python rocktalk/links/add_curated_links.py` adds the 15 DASC links (13 records).
2. `uv run python rocktalk/links/resolve_links.py`, then `download_worker.py` (`direct_file`).
3. Set the 13 bulletin datasets (status `skipped`) to `pending` in a transaction that checks the count. Then run `ingest_features.py --dataset-id <the 13 ids>` straight away. The dataset queue is shared with other sessions' workers, so the claim must be pinned to these rows.
4. `tag_unit_columns.py --dataset <id>` for each of them (it picks `Areal_Geol`/`Areal_Geog`), then `unit_coverage.py --refresh`.
5. `uv run python rocktalk/descriptions/kgs_legend.py --all --dry-run`, then without `--dry-run`. It writes `map_unit` rows and appends low-confidence rows to `review/pdf_dmu_queue.csv`.
6. `triage_status.py rollup` (Bulletin 37 is no longer `no_files`).
