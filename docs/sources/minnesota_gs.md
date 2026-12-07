# Minnesota Geological Survey (#19)

98 NGMDB records, all hosted on the University of Minnesota Digital Conservancy (DSpace 7 REST). Live runs 2026-12-05 to 2026-12-07.

**Result (live DB, 2026-12-07):**
- **Files:** 98 of 98 records have downloaded files (998 files). One zip stays `deferred_large` (Cass County `final_production.zip`, 6.67 GB; Cass is ingested from its other archives). Four NGMDB GeMS links are `skipped` (Cloudflare Turnstile); the same maps are downloaded from the Conservancy.
- **Geometry:** 97 datasets ingested, 1 skipped (Mound quadrangle: PDFs only, 7 units read from the sheet).
- **Unit column:** 95 of 97 tagged. The two without one are listed under "Known gaps".
- **Descriptions:** 1,694 of 1,881 feature unit codes described (90%), up from 754 of 1,568 (48%). 65 of 95 datasets are at ≥90%, up from 21 of 83.
- Every `map_unit` row has `description_source` and `source_locator` (1,596 `pdf_text`, 110 `pdf_ocr`, 71 `lookup_table`, 13 `attribute`, 13 `llm_extracted`).

The issue's target of ≥90% of codes described on every vector dataset is **not met**: 30 datasets are below it. The reasons are under "Known gaps".

## Findings
- **Bitstream URLs end in `/content`.** The file name is in `Content-Disposition` and in `storage_key`, not in the URL. `extract_pdf_dmu.rank_sibling_docs` read names from the URL, so it could not tell plates apart. It now reads the stored name too.
- **A county atlas has 6 to 10 plate PDFs**, and the surficial plate is rarely among the first five. The extractor's sibling cap was 5; it is now 12 (`MAX_DOCS`), and files named surficial (`pl3_sg.pdf`, `surficial_geology.pdf`) are read first. This one change accounts for most of the gain.
- **"St. Peter Sandstone" was cut to "St".** A stop after `St`, `Ste`, `Mt`, `Mts`, `Ft` or `Pt` no longer ends a unit name.
- **Old ArcInfo packages were read from the wrong coverage.** Eleven datasets had 1 to 731 polygons from an outline or index coverage. The current selection picks `sgpg`/`sgnt`; they only needed a re-ingest.
- **RHA-3 (southern Red River Valley) ships its coverages in `dos/rrv.exe`**, a self-extracting zip. `.exe` is now tried as a nested archive (its content is sniffed, not trusted).
- **RHA-2 and RHA-3 polygons carry only a six-digit `MGSCODE`.** `MGSCODE.TXT` inside `rrv.exe` gives the map label and name for each code. `rocktalk/ingest/mgs_codes.csv` holds its 38 rows (4434xx Red River, 4435xx southwestern Minnesota); the labels were checked against both plates' legends. `mgs_codes.add_labels` adds an `MGS_LABEL` column when a layer has `MGSCODE`, no filled label column, and at least 3 and at least half of its 443xxx codes are in the list. Those rows are name-only `lookup_table` rows.
- **Dakota County C-6 `sgpg.shp` has no `.prj`** and nothing beside it states a CRS. `rocktalk/ingest/manual_crs.csv` gives a CRS by the file's SHA-256, with evidence: its water polygons laid over St. Paul 30x60 (M-106) match best at zero offset in EPSG:26915.
- **Chisago aggregate map:** a shapefile made from a coverage cuts `SGPG83_DNR#` and `SGPG83_DNR-ID` to the same name; repeated column names are now renamed (`NAME_2`).
- **St. Louis County C-51 is one 8.4 GB zip**, 15.3 GB of it a raster geodatabase. `download_worker.py --partial-large` lists the zip's members over HTTP Range, leaves out any `.gdb` or folder group over 1 GiB (`ROCKTALK_PARTIAL_GROUP_BYTES`), repacks the rest and stores it as `<name>.partial.zip`. The file reference's `last_error` records what was left out. C-51 became 886 MB (1,808 of 13,802 members) and ingested with 34,070 polygons.
- **Scanned plates: the box labels are a darker shade of the fill, with no black ink.** This applies to the CD-era county atlases (Dakota, Fillmore, Ramsey, Rice, Stearns) and the regional plates (RHA-2 southwestern Minnesota, RHA-3 Red River). The Vermont raster legend reader (`rocktalk/descriptions/vgs_legend.py`, #30) now reads them with `--publisher mgs`:
  - Each box is binarised at an Otsu split of its own colours.
  - Boxes that touch are split where the fill colour changes.
  - Columns on skewed scans are followed.
  - Entries are read as hanging-indent paragraphs ("Name—description") under capitals or outdented section headings.
  - OCR of a shade label is often wrong, so the GIS unit name is a third signal beside the label and the name's abbreviation. On the atlases the name is `DESCRIPTIO`; on RHA-2/3 it comes from `mgs_codes.csv`. The names are matched over the whole page in rounds.
  - A page whose matches don't fit the GIS names is another plate's legend and is skipped (a Stearns plate whose legend has none of the surficial names).

  - The PDF that reads the most units gives all of its codes; another PDF only fills codes it lacks. Before this, a two-box legend on another Ramsey plate replaced the surficial plate's `sh`.
  - `--llm auto` sends the codes still without a description from any source to `extract_pdf_dmu`'s LLM pass (`pdf_dmu_llm`), over a full-page OCR of that main plate. The model returns line ids; the description is the OCR text of those lines, not the model's words. The rows are `llm_extracted`. Their codes are inferred, so they go to the review queue. Rows under 0.4 confidence are dropped.

  The rows are `pdf_ocr` (and `llm_extracted`) from extractor `vgs_legend`. Only codes that no other source describes are written. The seven plates went from 29 to 110 of 126 codes described from the boxes. The LLM pass (`--llm-backend claude-code`, about $0.44 estimated) added 13 more, making 123 of 126 (live 2026-12-07). Each of the 13 was checked against its GIS name; RHA-3 `Qwh`'s entry ends "High-relief sand dunes." Dry runs of all 23 Vermont datasets that have `vgs_legend` rows give the same rows as before, plus three boxes found that were missed before.

## Known gaps
- **Water, peat and undivided bedrock codes** (`W`, `oc`, `Pb`, `Pu`, `PA`, `b`, `bdrk`) have no legend entry on most sheets. They are the only misses on about 15 datasets.
- **Terrace and phase subscripts** (`Qat1`–`Qat5`, `Qd2`–`Qd9`, `T1`–`T3`): the sheet describes them in one entry. Blue Earth, Nicollet, Carlton, Belle Plaine North.
- **Scanned plates read by `vgs_legend` (3 of 126 codes left):**
  - Ramsey `tlg`: the LLM found the entry ("Till beneath … sandy lake sediment"), but the full-page OCR of it is garbled. The row was dropped at 0.36 confidence.
  - Dakota `b`: the LLM gave it a sentence fragment, dropped at 0.24.
  - RHA-2 `sd-c`: the LLM found no entry.
- **Weak older rows on the same plates:** 17 codes keep a generic-extractor row that isn't the code's legend entry.
  - Most are sentences that mention the code, often from another plate: Stearns `do` "This deposit is the most widespread and utilized aggregate source in the county"; Rice `dtc`, named "Some Des Moines lobe ice-contact deposits".
  - RHA-2 `tv` has `to`'s entry instead.
  - The codes: Dakota `t2` `st`; Rice `do` `dtc`; Fillmore `psg`; Stearns `a` `t` `do` `dot` `dsc` `so` `si` `sc` `wt`; RHA-2 `tsd` `tv` `sv`.
  - `vgs_legend` and the LLM both read the proper entries for these codes. `vgs_legend` writes only codes that no other source describes, so it leaves these rows as they are.
- **Geologic map of Minnesota, Quaternary geology (S-1): 0/54**, down from 5. The five were fallback matches of its upper-case `QGEOCODE` values that the re-run no longer produces. They were not checked before they were replaced.
- **No unit column:** Hennepin County (old atlas, C-4), whose label columns are empty and whose `MGSCODE` is `0` on 3,122 of 4,170 polygons; and Anoka 30x60 (M-97), which has only `MGSCODE` values outside the list.
- **St. Louis County (78/79):** `map_label` was set by hand over `MapLabel` (79 against 69 codes; `MapLabel` is empty on 2,952 polygons).
- **Cass `final_production.zip`** (6.67 GB) is still `deferred_large`. `--partial-large --ngmdb-id <id>` would store it in part.
- A one-word unit name before a dash ("Till—…") is dropped by the extractor.
- 461 `lookup_table` rows on Houston, Isanti, Renville, Sibley and Winona were deleted by hand: well-log stratigraphy, texture and symbol tables whose codes match no polygon. A re-ingest of those five would write them again.

## Runbook
```bash
# 1. zips over MAX_DOWNLOAD_BYTES, without their raster bulk
uv run python rocktalk/ingest/download_worker.py --partial-large --ngmdb-id 115062

# 2. re-ingest; clear a stale unit_column first (see docs/sources/maryland_gs.md)
uv run python rocktalk/ingest/ingest_features.py --reingest --dataset-id <uuid> ... --timeout 2400

# 3. unit columns
uv run python rocktalk/ingest/tag_unit_columns.py --dry-run --dataset <uuid> ...
uv run python rocktalk/ingest/tag_unit_columns.py --dataset <uuid> ...

# 4. descriptions (OCR needs the ocr group); then the PDF-only record
uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id <uuid> ...
uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --pdf-only --publisher 'Minnesota Geological Survey'

# 5. scanned plates (CD-era atlases, RHA-2, RHA-3): box labels + GIS names
uv run --group ocr python rocktalk/descriptions/vgs_legend.py --publisher mgs --dry-run --dataset-id <uuid> ...
uv run --group ocr python rocktalk/descriptions/vgs_legend.py --publisher mgs --dataset-id <uuid> ... --run-log run.jsonl \
    --llm auto --llm-backend claude-code   # LLM for what the boxes leave; without --llm a re-run drops those rows

# 6. coverage
uv run python rocktalk/units/unit_coverage.py --refresh --dataset <uuid> ...
```
The extraction of all 95 tagged datasets took about 1 h 50 min in four processes; most of it is OCR of figure PDFs inside the DVD zips.

## Per-record outcome
"Was" is the count before this work (2026-12-05); "—" means the dataset was not ingested or not tagged then.

| NGMDB id | Record | Polygons | Unit column | Was | Described | Codes without a description |
|---|---|---|---|---|---|---|
| 51535 | Aggregate resource potential of Chisago County, Minnesota | 845 | `MAP_LABEL` | — | 19/20 | `Pmc` |
| 99235 | Aggregate resource potential of Itasca County, Minnesota | 12673 | `MAPLABEL` | 23/34 | 30/34 | `PA` `Qkv` `Qt` `w` |
| 119571 | C-56, Geologic atlas of Cook County, Minnesota | 43973 | `MapLabel` | 0/40 | 39/40 | `Lakes` |
| 112388 | Geologic Atlas of Chisago County, Minnesota [Part A] | 1444 | `MAPLABEL` | 0/28 | 27/28 | `Pmc` |
| 115063 | Geologic atlas of Aitkin County, Minnesota | 1583 | `MapLabel` | 7/29 | 29/29 |  |
| 112393 | Geologic atlas of Anoka County, Minnesota [Part A] | 2121 | `MAPLABEL` | 27/28 | 27/28 | `Qcp` |
| 112408 | Geologic atlas of Becker County, Minnesota [Part A] | 10362 | `LABEL` | 0/18 | 18/18 |  |
| 112389 | Geologic atlas of Benton County, Minnesota [Part A] | 1455 | `MAPLABEL` | 19/20 | 19/20 | `PA` |
| 112392 | Geologic atlas of Blue Earth County, Minnesota [Part A] | 2587 | `MAPLABEL` | 22/27 | 22/27 | `Qat1` `Qat2` `Qat3` `Qat4` `Qat5` |
| 112403 | Geologic atlas of Brown County, Minnesota [Part A] | 901 | `MapLabel` | 7/16 | 15/16 | `Pu` |
| 87113 | Geologic atlas of Carlton County, Minnesota [Part A] | 3682 | `MAPLABEL` | 29/38 | 29/38 | `Pr` `Qd2` `Qd3` `Qd4` `Qd5` `Qd6` `Qd7` `Qd8` … |
| 112387 | Geologic atlas of Carver County, Minnesota [Part A] | 813 | `MAPLABEL` | 14/14 | 14/14 |  |
| 112409 | Geologic atlas of Cass County, Minnesota [Part A] | 404 | `maplabel` | 0/24 | 17/24 | `bdoc` `higc` `hioc` `htiw` `isoc` `istw` `ouc` |
| 112395 | Geologic atlas of Clay County, Minnesota [Part A] | 254 | `MapLabel` | 8/16 | 16/16 |  |
| 99233 | Geologic atlas of Crow Wing County, Minnesota [Part A] | 5077 | `MAPLABEL` | 0/25 | 24/25 | `w` |
| 19478 | Geologic atlas of Dakota County, Minnesota | 402 | `MAP_LABEL` | — | 22/23 | `b` |
| 112416 | Geologic atlas of Dodge County, Minnesota | 461 | `MapLabel` | 8/12 | 12/12 |  |
| 19479 | Geologic atlas of Fillmore County, Minnesota [Parts A and C] | 334 | `MAP_LABEL` | 0/7 | 7/7 |  |
| 51524 | Geologic atlas of Goodhue County, Minnesota [Part A] | 577 | `MAP_LABEL` | 0/14 | 13/14 | `b` |
| 19484 | Geologic atlas of Hennepin County, Minnesota | 4170 | — | — | — |  |
| 112411 | Geologic atlas of Hennepin County, Minnesota [Part A] | 3665 | `MapLabel` | 17/24 | 20/24 | `Afsi` `Aftci` `Qafhl` `bdrk` |
| 112399 | Geologic atlas of Houston County, Minnesota | 696 | `MAP_LABEL` | 0/6 | 5/6 | `Pu` |
| 112407 | Geologic atlas of Hubbard County, Minnesota | 444 | `MapLabel` | 9/18 | 18/18 |  |
| 112410 | Geologic atlas of Isanti County, Minnesota | 566 | `MapLabel` | 7/20 | 20/20 |  |
| 112404 | Geologic atlas of Kanabec County, Minnesota [Part A] | 781 | `MAPLABEL` | 2/4 | 3/4 | `Pu` |
| 112412 | Geologic atlas of Kandiyohi County, Minnesota | 718 | `MapLabel` | 9/11 | 11/11 |  |
| 115065 | Geologic atlas of Lake County, Minnesota | 152398 | `map_label` | 0/51 | 51/51 |  |
| 87112 | Geologic atlas of McLeod County, Minnesota [Part A] | 6 | `MAPLABEL` | 0/3 | 3/3 |  |
| 112401 | Geologic atlas of Meeker County, Minnesota [Part A] | 52 | `MapUnit` | 13/13 | 13/13 |  |
| 112397 | Geologic atlas of Morrison County, Minnesota [Part A] | 893 | `LABEL` | 0/38 | 30/38 | `Pu` `Qcdw` `Qctw` `Qigw` `Qitw` `Qmtw` `Qnoc` `Qtuc` |
| 112391 | Geologic atlas of Nicollet County, Minnesota [Part A] | 1300 | `MAPLABEL` | 3/22 | 15/22 | `Qat1` `Qat2` `Qat3` `Qat4` `Qat5` `Qs` `Qtc` |
| 112414 | Geologic atlas of Nobles County, Minnesota | 1501 | `MapLabel` | 3/9 | 9/9 |  |
| 112415 | Geologic atlas of Olmsted County, Minnesota | 1054 | `MapLabel` | 0/8 | 7/8 | `OCu` |
| 115613 | Geologic atlas of Otter Tail County, Minnesota | 12815 | `map_label` | 51/52 | 51/52 | `so` |
| 51525 | Geologic atlas of Pine County, Minnesota [Part A] | 2399 | `MAP_LABEL` | 0/24 | 23/24 | `Ppd` |
| 62251 | Geologic atlas of Pope County, Minnesota [Part A] | 1539 | `MAP_LABEL` | 0/28 | 27/28 | `w` |
| 19481 | Geologic atlas of Ramsey County, Minnesota | 378 | `MAP_LABEL` | 5/21 | 20/21 | `tlg` |
| 112402 | Geologic atlas of Redwood County, Minnesota [Part A] | 6702 | `MAPLABEL` | 9/19 | 18/19 | `w` |
| 112394 | Geologic atlas of Renville County, Minnesota [Part A] | 1867 | `LABEL` | 5/14 | 14/14 |  |
| 19482 | Geologic atlas of Rice County, Minnesota [Part A] | 397 | `MAP_LABEL` | 0/14 | 14/14 |  |
| 112413 | Geologic atlas of Rock County, Minnesota | 1372 | `maplabel` | 3/8 | 7/8 | `Psq` |
| 112398 | Geologic atlas of Sherburne County, Minnesota [Part A] | 391 | `MAP_LABEL` | 0/19 | 16/19 | `Pgd` `Qcc` `Quc` |
| 112390 | Geologic atlas of Sibley County, Minnesota [Part A] | 1993 | `MAPLABEL` | 0/24 | 24/24 |  |
| 115062 | Geologic atlas of St. Louis County, Minnesota | 34070 | `map_label` | — | 78/79 | `w` |
| 19489 | Geologic atlas of Stearns County, Minnesota [Parts A and C] | 1463 | `MAP_LABEL` | 0/25 | 25/25 |  |
| 115064 | Geologic atlas of Steele County, Minnesota | 503 | `MapLabel` | 12/12 | 12/12 |  |
| 87111 | Geologic atlas of Todd county, Minnesota [Part A] | 5355 | `MAPLABEL` | 32/32 | 32/32 |  |
| 51526 | Geologic atlas of Wabasha County, Minnesota [Part A] | 561 | `MAP_LABEL` | 6/13 | 12/13 | `OCu` |
| 112406 | Geologic atlas of Wadena County, Minnesota | 115 | `MAPLABEL` | 0/6 | 6/6 |  |
| 112405 | Geologic atlas of Washington County, Minnesota [Part A] | 3082 | `MAPLABEL` | 7/15 | 15/15 |  |
| 112400 | Geologic atlas of Winona County, Minnesota [Part A] | 579 | `MAPLABEL` | 0/7 | 6/7 | `Pu` |
| 112396 | Geologic atlas of Wright County, Minnesota [Part A] | 87 | `MAP_LABEL` | 5/12 | 12/12 |  |
| 19464 | Geologic map of Minnesota, Quaternary geology | 1091 | `QGEOCODE` | 5/54 | 0/54 | `CO` `DAG` `DAS` `DBE` `DBG` `DBT` `DCE` `DCG` … |
| 112422 | Geological mapping and 3D model of deposits that host ground-water … | 80 | `MAPLABEL` | 0/6 | 4/6 | `K_u` `preK_u` |
| 52276 | Quaternary geology - Otter Tail area, west-central Minnesota | 1999 | `MAP_LABEL` | — | 31/32 | `W` |
| 52274 | Quaternary geology - southern Red River Valley, Minnesota [part A] | 564 | `MGS_LABEL` | — | 15/15 |  |
| 78829 | Quaternary geology of the Crookston 30' x 60' quadrangle, northwest… | 1786 | `MAPLABEL` | 19/20 | 19/20 | `Qqp` |
| 81895 | Quaternary geology of the Fosston 30' x 60' quadrangle, northwest M… | 6184 | `MAPLABEL` | — | 22/23 | `w` |
| 78830 | Quaternary geology-Traverse-Grant area, west-central Minnesota [par… | 2155 | `MAPLABEL` | 39/40 | 39/40 | `w` |
| 52273 | Quaternary geology-southwestern Minnesota [part A] | 1561 | `MGS_LABEL` | — | 20/21 | `sd-c` |
| 52275 | Quaternary geology-upper Minnesota River basin, Minnesota [part A] | 1368 | `UNIT_CODE` | 18/23 | 18/23 | `Qblc` `Qdbc` `Qftd` `Qpag` `h2o` |
| 51528 | Surficial geologic map of the Belle Plaine North quadrangle, Carver… | 176 | `MAP_LABEL` | 7/10 | 7/10 | `T1` `T2` `T3` |
| 31336 | Surficial geologic map of the Jordan East quadrangle, Carver and Sc… | 293 | `UNIT_CODE` | — | 17/17 |  |
| 31335 | Surficial geologic map of the Jordan West quadrangle, Carver and Sc… | 244 | `UNIT_CODE` | 15/17 | 15/17 | `ft1s` `ft3s` |
| 31334 | Surficial geologic map of the Mound quadrangle, Carver and Hennepin… | — | — | — | — |  |
| 31338 | Surficial geologic map of the Shakopee quadrangle, Carver, Scott, a… | 423 | `UNIT_CODE` | — | 14/14 |  |
| 31337 | Surficial geologic map of the Victoria quadrangle, Carver County, M… | 408 | `UNIT_CODE` | — | 12/12 |  |
| 31165 | Surficial geologic map of the Waconia quadrangle, Carver County, Mi… | 352 | `MAP_LABEL` | 8/9 | 8/9 | `W` |
| 51527 | Surficial geologic map of the Watertown quadrangle, Carver, Hennepi… | 432 | `MAP_LABEL` | 8/8 | 8/8 |  |
| 78768 | Surficial geology of the Annandale quadrangle, Stearns and Wright C… | 302 | `MAPLABEL` | — | 5/5 |  |
| 31171 | Surficial geology of the Anoka 30 x 60 minute quadrangle, Minnesota | 4787 | — | — | — |  |
| 78773 | Surficial geology of the Austin 30' x 60' quadrangle, southeastern … | 1837 | `MAPLABEL` | 0/2 | 16/16 |  |
| 51530 | Surficial geology of the Baxter quadrangle, Cass, Morrison, and Cro… | 436 | `MAP_LABEL` | 9/11 | 11/11 |  |
| 52250 | Surficial geology of the Big Lake quadrangle, Sherburne and Wright … | 365 | `MAP_LABEL` | 12/12 | 12/12 |  |
| 51531 | Surficial geology of the Brainerd quadrangle, Crow Wing County, Min… | 279 | `MAP_LABEL` | 9/9 | 9/9 |  |
| 78769 | Surficial geology of the Buffalo West quadrangle, Wright County, Mi… | 263 | `MAPLABEL` | — | 5/5 |  |
| 78345 | Surficial geology of the Castle Danger quadrangle, Lake County, Min… | 38 | `MAPLABEL` | 5/6 | 5/6 | `Pb` |
| 59523 | Surficial geology of the Crown quadrangle, Anoka and Isanti Countie… | 375 | `MAP_LABEL` | 7/9 | 8/9 | `oc` |
| 87110 | Surficial geology of the Duluth Heights quadrangle, St. Louis Count… | 1196 | `MAPLABEL` | 9/12 | 9/12 | `Pb` `W` `oc` |
| 112419 | Surficial geology of the Duluth Heights quadrangle, St. Louis Count… | 1196 | `MAPLABEL` | 9/12 | 9/12 | `Pb` `W` `oc` |
| 52251 | Surficial geology of the Elk River quadrangle, Sherburne, Wright, a… | 449 | `MAP_LABEL` | 13/13 | 13/13 |  |
| 52257 | Surficial geology of the Faribault 30 x 60 minute quadrangle, south… | 1767 | `MAP_LABEL` | 25/28 | 25/28 | `Qbtc` `Qdg` `Qtr` |
| 52254 | Surficial geology of the French River and Lakewood quadrangles, St.… | 269 | `MAP_LABEL` | 12/13 | 12/13 | `Pb` |
| 51532 | Surficial geology of the Gull Lake quadrangle, Cass and Crow Wing C… | 344 | `MAP_LABEL` | 9/9 | 9/9 |  |
| 31172 | Surficial geology of the Hastings 30 x 60 minute quadrangle, Minnes… | 847 | `MAP_LABEL` | 27/33 | 27/33 | `Qrtr` `Qwgr` `Qwlr` `Qwrr` `Qwsr` `W` |
| 59527 | Surficial geology of the Knife River quadrangle, St. Louis and Lake… | 50 | `MAPLABEL` | 7/8 | 7/8 | `Pb` |
| 59524 | Surficial geology of the Lake Fremont quadrangle, Sherburne, Isanti… | 366 | `MAP_LABEL` | 7/8 | 7/8 | `oc` |
| 78828 | Surficial geology of the Mesabi Iron Range, Minnesota | 3376 | `MAPLABEL` | 19/20 | 19/20 | `Prk` |
| 78344 | Surficial geology of the Monticello quadrangle, Sherburne and Wrigh… | 264 | `MAPLABEL` | 9/9 | 9/9 |  |
| 84426 | Surficial geology of the Mora 30' x 60' minute quadrangle, central … | 7223 | `MAPLABEL` | 25/27 | 25/27 | `PA` `W` |
| 31164 | Surficial geology of the Rochester 30 x 60 minute quadrangle, Minne… | 1207 | `MAP_LABEL` | 15/16 | 16/16 |  |
| 78343 | Surficial geology of the Silver Creek quadrangle, Sherburne and Wri… | 464 | `MAPLABEL` | 7/7 | 7/7 |  |
| 51534 | Surficial geology of the St. Cloud 30 x 60 minute quadrangle, centr… | 4223 | `MAP_LABEL` | 0/37 | 35/37 | `PA` `Qcp` |
| 31163 | Surficial geology of the St. Paul 30 x 60 minute quadrangle, Minnes… | 3340 | `UNIT_CODE` | — | 38/43 | `Qnt` `Qntl` `Qntm` `Qu` `W` |
| 31173 | Surficial geology of the Stillwater 30 x 60 minute quadrangle, Minn… | 914 | `MAP_LABEL` | 20/29 | 20/29 | `Camb` `Opdc` `Pmcv` `Qa` `Qwgr` `Qwlr` `Qwrr` `Qwsr` … |
| 106973 | Surficial geology of the Twin Cities metropolitan area, Minnesota | 7139 | `MAPLABEL` | 0/57 | 53/57 | `COu` `Cj` `Cu` `W` |
| 59528 | Surficial geology of the Two Harbors quadrangle, Lake County, Minne… | 86 | `MAPLABEL` | 10/11 | 10/11 | `Pb` |
| 87108 | Surficial geology of the West Duluth quadrangle, St. Louis County, … | 1578 | `MAPLABEL` | 8/11 | 8/11 | `Pb` `W` `oc` |
