# Next Steps

Implementation of the bbox report app is code-complete but **untested end-to-end**. This document tracks what's left before shipping.

## 1. Fresh DB + env

- [x] Fresh `rocktalk` schema (named `ngmdb` until migration 017) in the `surficialgeology` database (legacy notebook tables — `ngmdb_item`, `ngmdb_item_xlink`, `crawl_metadata` — stay untouched in `public`)
- [x] Apply schema: `psql "$CONNECTION_STRING" -f rocktalk/schema.sql` (the URL's `options=-csearch_path%3Drocktalk,public` targets the `rocktalk` schema; `schema.sql` already includes migrations 001 and 002)
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/004_catalog_match.sql` (adds `catalog_match`, `filereference.catalog_key`, and the catalog filter on `dataset_file`; fresh installs get it from `schema.sql`)
- [ ] Existing DBs, after 004: `psql "$CONNECTION_STRING" -f rocktalk/migrations/005_dataset_file_catalog_key.sql` (`dataset_file` joins catalog files on `(resolver, catalog_key)`, so a catalog linked under several URLs, like OGS `ou.edu/ogs` and `ou.edu/ogs/maps/ogq`, still reaches every matched record)
- [ ] Apply `rocktalk/migrations/008_resolve_outcome.sql` to the existing DB (`page.resolved_url` / `resolve_chain` / `resolve_status`); fresh installs get it from `schema.sql`
- [x] `uv sync` (creates `.venv` from `pyproject.toml` / `uv.lock`; pyogrio wheels bundle GDAL 3.12 incl. OpenFileGDB on Linux x86_64)
- [ ] Fill in `.env` (copy `.env.example`): `CONNECTION_STRING`, `BUCKET_NAME`, `AWS_PROFILE` (or access keys), `AWS_REGION`

## 2. Repopulate upstream tables

- [ ] `uv run python rocktalk/links/seed_ngmdb_items.py` to fill `ngmdb_item` (the spider's seed list). It asks NGMDB for each of its five geologic themes and records an entry's tags in `themes`, and seeds the entries of the two map themes, surficial and bedrock: 5,093 rows on 2026-12-12 (992 surficial, 1,408 both, 2,693 bedrock). `--themes surficial` seeds the 2,400 of the surficial theme alone, and `--dry-run` only counts. The 534 entries tagged only structure, engineering or other are left out: bedrock topography, structure contours, tsunami inundation, shaded relief (`--themes` takes those too)
- [ ] `cd rocktalk && uv run python run_spiders.py` to refill `page`, `link`, `metadata`
- [ ] `uv run python rocktalk/links/match_mdeq_catalog.py` to link the 4 MDEQ records that only point at the shared Open-File Reports listing (OF-320–323) to their own publication posts (#37). Run before `resolve_links.py`.
- [ ] `uv run python rocktalk/links/match_fgs_catalog.py` to link the 69 Florida Geological Survey records (67 share a floridadep.gov login wall) to their files on `publicfiles.dep.state.fl.us` by series number, plus the MS146 ArcGIS layer (#25). Run before `resolve_links.py`.
- [ ] `uv run python rocktalk/links/match_usgs_pubs.py` to link the 15 USGS records that have no NGMDB link to their Pubs Warehouse record, by series number with a title check (#14). Run it before `resolve_links.py`. The USGS runbook, including `resolve_links.py --rerun-resolver usgs_pubs` and the `--publisher` worker runs, is in `docs/sources/usgs_pubs.md`.
- [ ] `uv run python rocktalk/links/resolve_links.py` to turn outbound links into `filereference` rows (`status='pending'`). The spider no longer writes `filereference` itself, so this is required.
- [ ] `uv run python rocktalk/ingest/download_worker.py` to pull archives into S3 (`filereference.status='downloaded'`)
  - `--ngmdb-id ID …` limits a run to the files of those records (one source issue at a time); `ingest_features.py` takes the same option

## 3. Catalog backfill (step 2)

- [ ] `uv run python rocktalk/ingest/backfill_datasets.py`
- [ ] Sanity check: `SELECT count(*), classification FROM dataset GROUP BY classification;` — expect ~2,305 rows based on prior scrape

## 4. Feature ingestion (steps 3–5) — smoke test first

- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/009_map_unit.sql` (adds `map_unit`, `map_unit_best`, `dataset.schema_family`; fresh DBs get it from `schema.sql`)
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/010_triage_status.sql` (triage statuses in `page.resolve_status`, `page.resolve_http_status` / `resolve_evidence_url`, `filereference.failure_status`, `record_status`, view `record_triage`; fresh DBs get it from `schema.sql`). It clears old `error` / `unobtainable` page statuses so the next `resolve_links.py` run classifies them
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/011_map_unit_search.sql` (`pg_trgm`, generated `map_unit.description_tsv` + GIN, trigram index on `map_unit.name`, `map_unit_source_rank()`, and `map_unit_best` re-created on top of it; backs `GET /units`, issue #11). The `ALTER TABLE ... ADD COLUMN ... STORED` rewrites `map_unit`, so run it before bulk-loading units if you can

### Triage: dead links, blocks, shared pages (issue #9)

`resolve_links.py` records why a page gave no files in `page.resolve_status` / `resolve_error` (dead link, WAF block, login wall, store, robots.txt, deleted ArcGIS item, ...) and skips those pages on later runs (`--recheck` to retry). Shared pages (linked by ≥3 records, or hand-listed in `resolve_links.GENERIC_URL_PATTERNS`) are fetched only to diagnose them and never get `generic_html` files; catalog resolvers record per-record matches in `catalog_match`.

- [ ] After downloads: `uv run python rocktalk/links/triage_status.py load-manual` (hand-researched statuses in `rocktalk/links/triage_manual.csv`: WVGES price-list records, MA ScholarWorks relocation), then `triage_status.py rollup`, then `triage_status.py report`
- [ ] Acceptance: `SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged';` is 0, and the report's "generic_html files from shared pages" is 0 (`triage_status.py purge-shared-generic --yes` removes any from earlier runs)
- [ ] Debug one URL without the DB: `uv run python rocktalk/links/triage_status.py probe <url>`
- [ ] Dry-run on a local archive first (no DB/S3): `uv run python rocktalk/ingest/ingest_features.py --local path/to/archive.zip` prints the detected schema family, chosen polygon layer, DMU row count and bbox

- [ ] Pick **one** known shapefile-backed dataset, run ingester, manually verify:
  - parquet written to `s3://$BUCKET/features/dataset_id=<id>/part.parquet`
  - `dataset.bbox_*` matches `ogrinfo -so` extent
  - `dataset.feature_count` matches `ogrinfo` count
- [ ] Then run full pass: `uv run python rocktalk/ingest/ingest_features.py`
- [ ] Investigate the `failed` pile — patterns likely fall into: missing CRS, corrupt zips, exotic formats, oversized files, and timeouts (`last_error` starting `timeout:`: reading the files took longer than `--timeout`, 10 min by default). Decide per-bucket whether to fix code or leave skipped.
- [ ] Re-ingest datasets that got a reference or point/line layer before #87 (County Atlas PLS grids, QDI/CWI points, cross sections, lakes, annotation; Indiana PLSS grids; e00 `ARC`/`LAB`): reset them to `status='pending', attempts=0`. A successful re-ingest replaces the dataset's ingester-sourced `map_unit` rows, `feature_unit_codes` and a `unit_column` the new layer lacks; a dataset that now has no polygon layer goes to `skipped`, and one that ends `skipped` or finally `failed` loses its features key, bbox, counts and ingester-sourced unit rows (a reviewed `unit_column` is kept). The list (236 datasets, PR #142) comes from re-running `select()` over every ingested and failed dataset against its S3 archives. Run it with `ingest_features.py --reingest --dataset-id <ids> --shard K/N` rather than setting rows to `pending`: `--reingest` claims each id from its current status, so other sessions' unscoped workers never see it, and drops a `unit_column` chosen for the old layer
- [ ] Re-ingest the 12 datasets whose maps ship as one package per plate (#133): NMBGMR GM-36 and GM-44, AZGS Santan, Sacaton, Agua Caliente/Baragan/Turtleback and Lower Agua Fria, MBMG Upper Clark Fork Valley, DOGAMI Dufur and Mill Creek, USGS OF 97-97, OF 97-98 and MF-2373. The ids are in the #133 PR. Run `ingest_features.py --reingest --dataset-id <ids>`, then `harmonize_units.py run --dataset-id <ids>` (a re-ingest replaces the `map_unit` rows and their harmonised values), then rebuild the tiles
- [ ] Re-ingest the 49 Oklahoma GS OGQ datasets that ship one shapefile per map unit (#24). Before the change each kept only its largest layer, so it had one unit and no `unit_column`. Reset them to `status='pending', attempts=0`: `UPDATE dataset SET status = 'pending', attempts = 0 WHERE publisher = 'Oklahoma Geological Survey' AND status = 'ingested' AND schema_family IS NULL AND unit_column IS NULL;`. Afterwards each has `unit_column = 'MapUnit'` and `feature_unit_codes` for every unit.
- [x] Re-ingest DDS 24, the Alaska DGGS multi-map repository, so it lends MP 29 (`53077`) the DMU rows of its "Steese White Mountains" map (#17). The split now lends a map's DMU rows to the NGMDB record the map is left to, for the codes that record's dataset has no description of. Run `ingest_features.py --reingest --dataset-id <DDS 24>`, then `harmonize_units.py run` for the datasets its `last_error` lists as lent. Expect MP 29 at 36/36. Steps: `docs/sources/alaska_dggs.md`. Done 2026-12-07 (#295): MP 29 was the only record lent rows, 36 of them, and is at 36/36. Every Alaska dataset with unit codes is now ≥90% described
- [x] Re-ingest the three Alaska DGGS maps whose unit column PR #155 set to `UNIT` by hand: RI 2000-1C, RI 2001-1B and RI 2001-1C (#17). Their stored `fgdc_metadata` rows are still the `SURFBED` surficial/bedrock flag's. The sidecar search now reads their prose codesets and keeps `UNIT`'s own FGDC domain, so it picks `UNIT` itself. Run `ingest_features.py --reingest --dataset-id <ids>`, then `harmonize_units.py run --dataset-id <ids>`. Expect 27/27 and 20/21 twice (`Qd1` undescribed). Ids and checks: `docs/sources/alaska_dggs.md`. Done 2026-12-03: 27/27, 20/21 and 20/21

Layer selection without a detected schema family (#87): only polygon layers qualify, reference layers (PLS grids, well data, cross sections, link hotspots, annotation, labels, and cultural/hydrographic/border layers without a geology name) are never chosen, and the layer name ranks ahead of the container kind: surficial geology > other geology / aquifer units > generic polygon > anything else (derived maps such as depth to bedrock, bedrock topography and sand models count as "anything else"). Then gdb > gpkg > loose shapefiles > e00, then polygon count. A family's polygon pattern never picks a reference layer either (SDGS `<Quad>_Cross_Section_AA_Geology` matches `<Quad>_Geology`), and a reference container (`xsec_model.gdb`, `pls.e00`) gets no family.

One map shipped as several packages (#133, `detect_schema._plates()`): when a publication ships each plate of a map as a container of its own (NMBGMR GM-36: `RoughandReadyHills_GM-36.mpk` + `SleepingLadyHills_GM-36.mpk`, one 7.5′ quadrangle each), every plate is read into the one dataset. A plate is a family selection from another container that reads like the first (the same family, or GeMS / NCGMP09 / partial GeMS), has its unit column, and whose EPSG:4326 extent overlaps no plate already taken by more than 25% of the smaller one; the plates must also link up through neighbours no farther apart than the larger one's size (ISGS `rome-sg.zip` also bundles the Prairietown quadrangle, 2° away, which is not a plate of Rome). An ArcInfo coverage's extent comes from its `ARC` layer. Correlation charts, legends and explanations drawn in map coordinates (OF 97-97 `alq_corr.e00`) are reference layers, never plates. Copies of a plate (`.mpk` + `-gdb.zip`, an `.mpk`'s `v10/` + `v105/`, a gdb and its shapefile export) overlap fully and are read once. The plates' DMUs and sidecars are merged: one `map_unit` row per code and source, the longest description winning (the first plate's on a tie), each row with its own plate's file reference. Family selections passed over are logged with their extents (`passed over ...`); one with `extent unknown` may be a plate this rule misses.

One polygon layer per map unit (#24, `detect_schema.unit_layers()`): a group whose polygon layers are mostly named like unit symbols (`Qal.shp`, `Qtg1.shp`, `Pgr_polygon.shp`, `af.shp`) is read as one map-unit layer. It needs at least 3 capitalised names, layers with no unit attribute of their own, and no polygon layer named like a geologic map. Each feature takes its layer's name, without a `_polygon` suffix, as its `MapUnit`, keeps its layer name as `source_layer`, and the dataset's `unit_column` is `MapUnit`. `Water` counts as a unit; point and line layers, and polygons named for something else (`Map_Extent`, `Tailings`, `Large_Collapse`), are left out.

### Florida Geological Survey statewide map (#25) and county maps (#289)

All 69 FGS records have downloaded files via `match_fgs_catalog.py`. Only Map Series 146 (NGMDB 54101, the 2001 state geologic map) has GIS: the ArcGIS layer `FGS_PUBLIC/MapServer/6`, 37 polygons. Its first export failed with HTTP 500 because the server cannot build all 37 full-resolution polygons in one query. `export_layer_geojson` now halves a page on 5xx or a timeout.

The other 68 records (county maps OFMS 3–68 and RI 123) are archetype C: documents, no GIS. Their unit descriptions come from the sheets themselves (#289). Done on the live DB on 2026-12-07: all 68 records have rows, 451 units, all described and harmonised. Per-record results and known limits are in `docs/sources/florida_gs.md`.

- County maps, OFMS 3–68 (67 records): `rocktalk/descriptions/fgs_county.py --all` reads each sheet's legend (OFMS 13–68) or text column (the radon maps, OFMS 3–12). The sheets' text is plotter-pen strokes with no text layer, often drawn sideways; the script finds the text blocks, turns each upright and OCRs it. OFMS 66 is a scan with a text layer (two records, one page each). Rows are `pdf_ocr` (`pdf_text` for OFMS 66), tagged `source_locator.extractor = 'fgs_county'`, and replace the generic extractor's rows from the 2026-11-19 gap run. To redo one: `uv run python rocktalk/descriptions/fgs_county.py --dataset-id <uuid> [--pdf-dir <folder of the public PDFs>]`, then `harmonize_units.py run --dataset-id <uuid>`.
- RI 123 (NGMDB 119383): plate 1 has a text-layer DMU of 7 units, which `extract_pdf_dmu.py --dataset-id f468f3ae-6dc5-4ccf-8fad-0d0ba53c026b` reads. Its note line `Use: As a professional courtesy ...` is no longer taken for a unit, and the `(Qh) - ` echo of the code is dropped from the text.
- OFR 80 was not used to describe the county units (no borrowed descriptions): every county sheet carries its own unit text.

- [ ] Re-queue the layer and the dataset. The download and ingest workers then pick them up with the rest of their queues:
  ```sql
  UPDATE filereference SET status = 'pending', attempts = 0, failure_status = NULL, last_error = NULL
   WHERE url = 'https://ca.dep.state.fl.us/arcgis/rest/services/OpenData/FGS_PUBLIC/MapServer/6';
  UPDATE dataset SET status = 'pending', attempts = 0, last_error = NULL
   WHERE source_url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_54101.htm';
  ```
- [ ] `download_worker.py`, then `ingest_features.py`. Expect schema family `fgs`, 37 features and 37 `attribute` units. Those units carry the code, name, age and the LITHOLOGY rock list (as `geomaterial`), and no description.
- [ ] `uv run python rocktalk/descriptions/extract_fgs_ofr80.py` (use `--dry-run` first). It writes 37 `pdf_text` rows from Open-File Report 80, the map's companion text. Then run `harmonize_units.py run`.
- [ ] Coverage counts these descriptions only where `map_unit_best` puts described rows first (migration 018, #41). Otherwise the undescribed `attribute` rows rank first. The live DB already has that ordering: on 2026-11-19, 37/37 codes were matched and described.

### South Carolina GS statewide map (#31)

GGMS-1 (NGMDB 42956), the one SCGS record with a file, has vector data NGMDB doesn't link: SCGS's "SC Geologic Map" feature layer, 22 polygons with a description on every unit. `curated_links/south_carolina_gs.csv` attaches it and schema family `scgs_general` reads it.

- [x] Run the five steps in `docs/sources/south_carolina_gs.md` ("Runbook"): add the curated link, resolve, download, re-queue the dataset and delete its four misread `pdf_text` rows, then ingest. Expect 22 features and 22 described `attribute` units. Done 2026-12-07: 22 features, 22 / 22 codes described. Harmonized (rules + LLM), tiles rebuilt; #31 closed

### Known risks in the ingester that will surface here

- **geopandas `to_parquet` geom encoding**: the API assumes `geom` is queryable by DuckDB spatial directly. If geopandas writes WKB, the API's `ST_Intersects(geom, ...)` needs `ST_GeomFromWKB(geom)`. Check first query; adjust `rocktalk/api/main.py:_features_for` if needed.
- **attrs JSON size**: large attribute tables (e.g., detailed soil polygons) will bloat parquet. If this hurts query perf, revisit the "single JSON blob" decision and promote common columns to typed cols.
- **`.gdb` directory handling**: OpenFileGDB driver requires GDAL ≥3.4. Older pyogrio wheels may fall back to ESRI's proprietary driver (not bundled) and fail on FileGDB.

## 5. Unit-column tagging (step 6)

- [ ] `uv run python rocktalk/ingest/tag_unit_columns.py --dry-run --csv outcomes.csv` (auto / ambiguous / rejected / none counts, per publisher; writes nothing)
- [ ] `uv run python rocktalk/ingest/tag_unit_columns.py` (auto pass)
- [ ] `uv run python rocktalk/ingest/tag_unit_columns.py --review` for ambiguous and rejected rows
- [ ] Re-run the tagger after `extract_pdf_dmu.py` (#6) and other description extractors. When a dataset has `map_unit` rows, the tagger picks the column whose codes they document, whatever its name (#114). So new PDF rows can settle datasets that were ambiguous or had no candidate column
- [ ] Spot-check: pick 5 datasets, confirm `unit_column` value is actually the map unit label
- [ ] Kansas GS (#32): once the DASC historical county geology datasets are ingested and tagged (`Areal_Geol`/`Areal_Geog`), run `uv run python rocktalk/descriptions/kgs_legend.py --all`. It reads the KGS sheet legends into `map_unit`. Run order and results: `docs/sources/kansas_gs.md`
- [x] Kansas GS (#32), M-118: link, download and ingest the `statewide_geology` feature service (polygons plus a 30-unit description table). Live 2026-12-07 (#299): 3,385 features, 30 of 30 codes described by the service's DMU table. Steps and results: "M-118 from the feature service" in `docs/sources/kansas_gs.md`
- [ ] Minnesota GS (#19): 37 of 95 datasets are still under 90% of codes described. What is left (scanned RHA plates and CD-era atlases, water and bedrock codes, the Cass 6.67 GB zip, two datasets without a unit column) and the run order are in `docs/sources/minnesota_gs.md`
- [ ] Vermont GS (#30): after the Vermont datasets are ingested, run `uv run python rocktalk/descriptions/vgs_legend.py --all` (needs the `tesseract` binary). It reads the map-sheet legends (scans and kerning-split sheets) into `map_unit` for codes nothing else describes. Its rows are tagged `source_locator.extractor = 'vgs_legend'`; `extract_pdf_dmu.py` leaves tagged rows alone. Results: `docs/sources/vermont.md`

### Unit join coverage (#7)

- [ ] Apply `rocktalk/migrations/012_unit_join_coverage.sql`
- [ ] `uv run python rocktalk/units/unit_coverage.py --refresh` once: backfills `feature_unit_codes` for datasets ingested before 012 and renormalises existing `map_unit` codes (they were trim-only)
- [ ] After #40 (a leading GeoAge period glyph is now mapped: `*a` → `IPa`, `_cu` → `Ccu`; overlay labels `Q on Ce` / `water CZl` list their parts): `uv run python rocktalk/units/unit_coverage.py --refresh` renormalises stored codes. 33 datasets have codes that start with a glyph. On the 2026-11-19 data, one dataset gains a match, none loses one, and no two codes collapse into one
- [ ] To re-ingest only some datasets, set them to `status='pending', attempts=0` and run `ingest_features.py --dataset-id <uuid> ...`. Other pending rows are left for a later run. `docs/sources/maryland_gs.md` lists the 22 Maryland GS datasets to re-ingest after #40
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/020_dataset_split.sql` before running the #157 ingester (dataset status `split`, unique `(source_page_id, source_layer)` for map rows; fresh DBs get it from `schema.sql`). Then re-ingest DDS 24 and finish its maps: see `docs/sources/alaska_dggs.md`
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/021_feature_unit_match_described.sql` (`feature_unit_match` takes a described match over an undescribed one, then method order; fresh DBs get it from `schema.sql`). Only composite labels change: a composite whose own row only names it (UGS `Qlgb/Qafo` from the GIS unit table, SDGS `Xqss - Inferred`) now matches a described part. The issue #16 estimate: 206 Utah codes, Utah from 104 to about 112 of 132 datasets at ≥90%. The API labels polygons by the same rule from the same deploy (`GET /features/at` shows the part's row, `Qlgb`, for such a polygon). Until 021 is applied, coverage lags the API on these codes. Take `unit_coverage.py --format csv` before and after to see which datasets move
- [ ] `uv run python rocktalk/units/unit_coverage.py --unmatched` (or `GET /coverage`, served with `ENABLE_COVERAGE_ENDPOINT=1`): per-dataset match and description rates. Every source issue reports this as its acceptance metric

### NPS GRI (#41)

All 9 records are downloaded, ingested as `nps_gri` and described from the map document's outline: 535 of 568 feature codes (94.2%), 8 of 9 datasets at ≥90% (2026-12-07). `docs/sources/nps_gri.md` has the per-park table and why DINO stays at 80%.

- [x] Migration 018 (`map_unit_best` takes a described row over an undescribed one), and `extract_pdf_dmu.py --dataset-id` + `harmonize_units.py run --dataset-id` for the 8 ingested datasets. Checked on 2026-12-05: 453 `pdf_text` rows beside 884 `lookup_table` rows
- [x] Craters of the Moon (NGMDB 103828): NPS deleted the linked reference (1045906, `no_files`). `curated_links/nps_gri.csv` links the public 1:24,000 replacement, reference 2313650. Done 2026-12-07 (#290): 829 polygons, 96 / 96 codes described. The commands as run are in `docs/sources/nps_gri.md`. The runbook:
  ```sh
  uv run python rocktalk/links/add_curated_links.py
  uv run python rocktalk/links/resolve_links.py
  uv run python rocktalk/ingest/download_worker.py --ngmdb-id 103828
  uv run python rocktalk/ingest/ingest_features.py --ngmdb-id 103828
  ```
  then `extract_pdf_dmu.py --dataset-id <uuid>` and `harmonize_units.py run --dataset-id <uuid>` for the new dataset. A local dry run described 108 / 108 units, all 96 polygon codes
- [x] Optional: LISP's `lisp_geology_gis_readme.pdf` (`DownloadFile/686600`) failed with a 504 and is `unreachable`; the URL answers 200 now. Retried and downloaded 2026-12-07
- [ ] DINO's 18 Mellen Hill units are described only in a scanned columnar section (PDF page 157). Decided 2026-12-07: transcribe it by hand as `manual` rows (#318), which would take DINO from 76 to about 89 of 95

### Montana BMG (#26)

58 of the 60 MBMG records are downloaded. The vector datasets come in three shapes, and in none of them does the GIS carry the unit text: `MapUnitDesc` is empty in every `*_legacy.gdb`, and the ArcInfo `contacts` coverages have only `MBMG_CODE`. The descriptions are in the report PDF.

- `gems` (21, `*_DataBundle.zip`): GeMS DMU, already described.
- `mbmg` (13, `MBMG4xx_<Quad>.zip`): `<quad>_legacy.gdb` + `Shapefile/`. The family now accepts the gdb's own column names, so the gdb is read instead of the 10-character-truncated shapefile. Codes are typed in GeoAge (`*Ma` = `IPMa`, `p_gg` = `pCgg`).
- `mbmg_arcinfo` (18 + Silver Bow, `<quad>_<scale>k.zip`): the `contacts` coverage/e00 keyed by `MBMG_CODE`, in MBMG's own glyphs (`&` Pennsylvanian, `^` Cambrian, `@` Triassic). `geol_regions` (mines, clinker, alteration) is never the map-unit layer.

`extract_pdf_dmu.py` matches PDF codes through the family's glyphs (`dataset.schema_family`). It also reads `--` as a name/description dash, reads `/Rotate`d sheets, skips a table of contents ahead of the DMU heading, and keeps sub-unit paragraphs ("Cody Shale: ...") under an undivided unit.

A dry run (local copies, read-only, `--no-ocr`, `map_unit_best` ordered as in migration 018) took the 53 vector datasets from 519 to 1,539 of 1,861 feature codes described (27.9% to 82.7%), and from 20 to 33 datasets at ≥90%. Of the rest, OF-503 Ringling East's DMU lists names only, OF-505 Jefferson Valley's report doesn't describe most of its units, and others print some units as a name with no text or share one paragraph between several codes.

- [x] Superseded pages (OF-460, OF-469) were `unreachable`; re-resolve them as `dead_link` / `no_files`:
  ```sql
  UPDATE page SET resolve_status = NULL
   WHERE url IN ('http://www.mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=31187&',
                 'http://www.mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=11340&');
  ```
  then `resolve_links.py` (only pages with a NULL status are resolved) and `triage_status.py rollup`
- [x] Re-ingest the non-GeMS MBMG datasets so they pick up the new family, layer and unit column (the ingester also takes any other `pending` rows). NULL the unit column: a re-ingest keeps an old one the new layer still has:
  ```sql
  UPDATE dataset SET status = 'pending', attempts = 0, unit_column = NULL
   WHERE publisher = 'Montana Bureau of Mines and Geology' AND status = 'ingested'
     AND schema_family IS DISTINCT FROM 'gems';
  ```
- [x] `018_map_unit_best_described.sql` must be applied (see the #41 section above). Without it the undescribed `attribute` rows outrank `pdf_text`, and none of this shows in coverage
- [x] Extract and harmonise. `--no-ocr` because most MBMG reports have a sparse cover or figure page, which today sends the whole report through `ocrmypdf --force-ocr`:
  ```sh
  for id in $(psql "$CONNECTION_STRING" -Atc "SELECT id FROM dataset
      WHERE publisher = 'Montana Bureau of Mines and Geology' AND status = 'ingested'"); do
    uv run python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id "$id" --no-ocr
    uv run python rocktalk/units/harmonize_units.py run --dataset-id "$id"
  done
  ```
- [x] `uv run python rocktalk/units/unit_coverage.py --unmatched`, then report on #26. Done 2026-11-19: 1,566 of 1,861 codes described (84.1%), 33 of 53 datasets at ≥90%

**Report label variants (2026-11-21).** MBMG reports print many codes differently from the GIS:
- the Cambrian symbol as `Є` (Cyrillic) or `€`, or as a plain-font caret;
- footnote marks (`Tmva*`);
- spaced subscripts (`Qat 1`);
- three-part kerning splits (`P IP Ms`);
- composites whose only text is "Includes ... Formations."

`extract_pdf_dmu.py` and the normaliser now read these; see `docs/sources/montana_bmg.md`. An offline run on the 32 non-GeMS datasets, with files fetched from mbmg.mtech.edu, took them from 1,033 to 1,111 of 1,344 codes described, and from 11 to 18 datasets at ≥90%. No code was lost. Of the 233 codes left, 143 appear in no MBMG text and most of the rest are name-only heads, so the non-GeMS ceiling is about 89%.

- [ ] The normaliser now maps `Є` and `€` to `C`. A stored code containing either would keep its old norm until refreshed, so check:
  ```sql
  SELECT 'feature_unit_codes', count(*) FROM feature_unit_codes WHERE unit_code_raw ~ '[Є€]'
  UNION ALL
  SELECT 'map_unit', count(*) FROM map_unit WHERE unit_code_raw ~ '[Є€]' OR unit_code_norm ~ '[Є€]';
  ```
  If either count is non-zero, run `unit_coverage.py --refresh --dataset <id>` for those datasets.
- [ ] Re-extract and harmonise the non-GeMS MBMG datasets. This reads about 140 MB of report PDFs through the S3 cache; the zips hold no PDFs:
  ```sh
  for id in $(psql "$CONNECTION_STRING" -Atc "SELECT id FROM dataset
      WHERE publisher = 'Montana Bureau of Mines and Geology' AND status = 'ingested'
        AND schema_family IS DISTINCT FROM 'gems'"); do
    uv run python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id "$id" --no-ocr
    uv run python rocktalk/units/harmonize_units.py run --dataset-id "$id"
  done
  ```
- [ ] `uv run python rocktalk/units/unit_coverage.py --unmatched`, then report on #26. If the offline gain carries over, expect about 1,644 of 1,861 codes (88.3%) and 39 of 53 datasets at ≥90%

**Heads set apart from their text (2026-12-05).** `extract_pdf_dmu.py` now splits a head from the paragraph below it, gives a composite's first member paragraph to the unit the GIS names so (OF 529), shares one paragraph between heads stacked over it (OF 271), and doesn't take a one-sentence pointer to another report as a description (OF 481). Offline: 1,111 to 1,120 of 1,344 codes on the 32 non-GeMS datasets; see `docs/sources/montana_bmg.md`.

- [x] Re-extract and harmonise the non-GeMS MBMG datasets with the loop above. Done 2026-12-05: 1,634 to 1,653 of 1,874 codes described (88.2%), 38 to 40 of 53 datasets at ≥90% (OF 271 and OF 506 added)

**Ages under the wrong heading (2026-12-11).** `extract_pdf_dmu.py` drops a heading's age that the unit's name or printed code contradicts, and reads a head's own age past closing notes ("(Qf of Kellogg and Williams, 2000)*"). See `docs/sources/montana_bmg.md`.

- [x] Re-extract the 32 non-GeMS datasets and Lower Seymour Lake (`7825276e`, the one GeMS sheet whose rows are the PDF's) with the loop above, then `harmonize_units.py run --redo --dataset-id <id>` for each. Done 2026-12-11: 105 `age_text` values changed, nothing else
- [x] After any MBMG re-extract, rerun the publisher's unit-group upkeep: the rewrite gives PDF rows new ids, which clears canonical rows and drops borrows. The 12-05 run skipped this.
  ```sh
  P="Montana Bureau of Mines and Geology"
  uv run python rocktalk/units/group_units.py run --publisher "$P"
  uv run python rocktalk/units/canonical_units.py run --publisher "$P"
  uv run python rocktalk/units/borrow_descriptions.py run --publisher "$P"
  ```
  Done 2026-12-11: 115 NULL canonical rows refilled, borrowed codes 5 to 20 (1,673 of 1,874 with borrows)
- [ ] Rebuild and upload the tiles, so the map shows the corrected ages and the 15 new borrowed descriptions
- [ ] Other publishers pick up the age rule on their next re-extract. A replay over every stored PDF row says 2,626 of 20,350 would change (USGS, AZGS, CGS, UGS and SDGS the most)

### Descriptions from PDFs and scans (#6)

`rocktalk/descriptions/extract_pdf_dmu.py` reads the map-sheet legend or pamphlet DMU of datasets whose descriptions exist only in a PDF or a scan (archetypes B and C) and writes `map_unit` rows with `description_source` `pdf_text`, `pdf_ocr` or `llm_extracted`, and `source_locator` = `{filereference_id, page, bbox, match_method, verified}`. Codes are checked against the dataset's feature codes (B) or kept unverified (C). Rows below 0.7 confidence are written and also appended to `review/pdf_dmu_queue.csv`.

- [ ] OCR needs the `tesseract` binary (`apt install tesseract-ocr`) and the `ocr` dependency group, so run the commands below with `uv run --group ocr`. Without `ocrmypdf` the run stops at once; `--no-ocr` runs anyway and logs datasets whose only documents are scans as `needs_ocr`, which the next run retries.
- [ ] Dry run on a few datasets first: `uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --all --limit 20 --dry-run`. It prints per-dataset coverage and writes nothing.
- [ ] Full run, rules only: `uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py --all`. Candidates are datasets with a downloaded PDF/image sibling and no description from GeMS, lookup tables, attributes or metadata (`--include-described` adds those). Each dataset is logged to `review/pdf_dmu_runs.jsonl`, and a rerun skips logged datasets (`--redo` to redo them), so a stopped run resumes. Errors and `needs_ocr` datasets are retried, and an `--llm` run also retries datasets that an earlier rules-only run (or one out of LLM budget) left under the LLM thresholds. Per dataset it tries up to `--max-docs 12` siblings (files named for the surficial map first, then pamphlet/text/plate names, skipping files over `--max-mb 200`) and keeps the one that matches the most codes.
- [ ] Optional LLM pass for layouts the rules miss: add `--llm auto --llm-backend claude-code` (or `api`). `auto` asks only when the rules leave the best document under 90% code coverage (B) or under 3 units (C), with one request per dataset, on its best document. The model gets the lines with their boxes and returns line ids, so descriptions are verbatim PDF text. Codes outside the feature set are rejected, and codes it inferred because the legend box was unreadable land in the review queue. `--llm-max-usd` (default 5) caps the run's spend; the run output reports `llm_usd`.
- [ ] Single files: `uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py sheet.pdf --gis Jolly.gdb --layer Jolly_Geology --code-col Formation_Symbol --name-col Formation_Name --out units.json`.
- Acceptance checks against the issue's test PDFs: `DMU_TEST_PDF_DIR=<dir> uv run pytest tests/test_extract_pdf_dmu.py` (layout in the test file).
- [ ] After the run: `harmonize_units.py run` picks up the new rows, and `unit_coverage.py` shows the description rate going up.
- [ ] Oklahoma GS OGQ sheets (#24, `docs/sources/oklahoma_gs.md`): re-run the extractor on the 68 non-GeMS OGS datasets. It reads members described inside a formation's entry, composite boxes, the `IPMsg`/`TRtr` spellings and Cambrian `_` bars, and it stops a box's text at subsurface-only entries and the References. A dry run first:
  ```sh
  ids=$(psql "$CONNECTION_STRING" -Atc "SELECT '--dataset-id=' || id FROM dataset WHERE publisher = 'Oklahoma Geological Survey' AND status = 'ingested' AND schema_family IS NULL")
  uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py $ids --dry-run
  uv run --group ocr python rocktalk/descriptions/extract_pdf_dmu.py $ids
  uv run python rocktalk/units/unit_coverage.py --refresh $(echo "$ids" | sed 's/--dataset-id=/--dataset /g')
  ```
  `--refresh` merges OGQ-88's `Xbr\r\nXbr` code into `Xbr`. Then `for i in $ids; do uv run python rocktalk/units/harmonize_units.py run --redo "$i"; done` (one `--dataset-id` per run; `--redo` because re-extracted rows keep their old harmonised values, and some descriptions changed unit: OGQ-44/59/60 `Pbv`, OGQ-58 `Qcs`, OGQ-77A `Pv`), and rebuild the tiles. Expect about 885 of 919 codes described across the 78 datasets (862 of 920 before). 30 of the misses are `Water`, which no OGQ legend describes.
- [ ] Before re-running other publishers, compare this branch with `main` on the non-OGS PDFs the live `--all` run extracted, as was done for #24's first change (89bb834). The box-legend changes (composite boxes, the cut at boxless caps heads, label pieces read left to right, the column's right edge from its full lines) apply to every box legend.

### Lithology and age harmonisation (issue #12)

`rocktalk/units/harmonize_units.py` gives every `map_unit` row a GeMS GeoMaterial term (`geomaterial_std`) and an age interval in Ma (`age_max_ma` / `age_min_ma` plus the interval names). Each value records its method (`source|rule|llm|manual`), a 0–1 score, and the evidence that decided it. The source columns (`geomaterial`, `age_text`) are left as ingested.

- Vocabularies live in `rocktalk/harmonize/vocab/`:
  - `geomaterial_dict.csv`: the GeMS tools' `GeoMaterialDict`, 101 terms.
  - `geomaterial_crosswalk.csv`: legacy GeMS terms and NCGMP09 GeneralLithology terms. Add rows as `report` surfaces new values.
  - `geologic_time.csv`: the ICS 2023/09 chart down to stages (Ordovician to Neogene), plus Tertiary, USGS Precambrian W/X/Y/Z, Wisconsinan/Illinoian, North American regional stages (Desmoinesian, Wolfcampian, Chesterian, ...; bounds are approximate ICS correlations) and Historical.
- Age sources, best first: the age field (misspelt interval names are matched there), the unit name, a description parenthetical that holds only an age ("Morrison Formation (Upper Jurassic)"), "Historical" for `"Made" or human-engineered land`, and the unit-code prefix. Code prefixes that agree with the age field on 95%+ of units (Q, T, K, J, TR, Z, IP, pC and any two-symbol run such as QT; 98.5% together) score 0.5 and clear review; single letters other conventions reuse (M, P, O, C, D, S, W, X, Y) score 0.3 and stay in it. Water and unmapped areas never go to review for a missing age.
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/014_harmonize_map_unit.sql` (fresh DBs get it from `schema.sql`)
- [ ] `uv run python rocktalk/units/harmonize_units.py run` runs the rules only, on rows not yet harmonised. Use `--redo` to recompute everything except `manual` values, or `--dry-run` to write nothing.
- [ ] `uv run python rocktalk/units/harmonize_units.py report`. Acceptance: `gems_passthrough.rate` ≥ 0.95. `gems_values_not_in_vocab` and `top_unparsed_age_text` show what to add to the crosswalk and the time vocab (`top_unparsed_age_text` counts age fields whose age came from a fallback too).
- [ ] After changing the rules or vocabularies: `run --redo` (rules only; keeps `llm` and `manual` values) to recompute and refresh the review queue.
- [ ] Optional: `run --redo --llm` classifies units the rules leave below 0.7 with Claude (`claude-opus-5-5`, effort `low`), one call per low-confidence unit; try `--dataset-id` or `--limit` first. Two backends:
  - `--llm-backend api` (default): the Messages API, billed per token. Needs `ANTHROPIC_API_KEY` or `ant auth login`.
  - `--llm-backend claude-code`: one headless `claude -p` run per unit on Claude Code's login, so a Pro or Max plan covers it and its usage limits apply. About 3 s per unit. The run output's `llm_api_equivalent_usd` is what the same calls would have cost on the API.
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/015_map_unit_llm_at.sql` (`map_unit.geomaterial_llm_at`, set whenever the LLM answers for a unit; fresh DBs get it from `schema.sql`)
- [ ] Full LLM pass, resumable: `run --llm --llm-backend claude-code --needs-llm`. It selects only units below 0.7 that the LLM hasn't answered for yet (about 7,800) and commits after each unit, so when a usage limit stops it, run the same command again later. A rules-only `run --redo` keeps LLM results, the way it keeps `manual` ones.
- The review queue holds one row per unit: each run replaces the rows of the units it processed, drops the ones that no longer need review, and keeps any `manual_*` values already filled in.
- [ ] Review: low-confidence rows are appended to `review/harmonize_queue.csv`, next to #6's `review/pdf_dmu_queue.csv`. Fill `manual_geomaterial` (a vocab term) and/or `manual_age_text`, then run `harmonize_units.py apply-review review/harmonize_queue.csv`. Manual values are never overwritten.
- [ ] Evaluation:
  1. `harmonize_units.py sample --n 100` draws a sample into `review/harmonize_sample.csv`, stratified by schema family and archetype A/B/C. `--by method` instead stratifies by how the stored GeoMaterial was decided and whether it cleared review: 25 LLM accepted, 25 LLM in review, 25 rule accepted, 15 rule in review, 10 source pass-through. That judges each method and the 0.7 cut with the same labelling effort. The CSV doesn't show the answers; each unit's stratum and the stratum sizes go to `review/harmonize_sample.strata.json`.
  2. Hand-label `gold_geomaterial` and `gold_age_text` (or `gold_age_max_ma` / `gold_age_min_ma`).
  3. `harmonize_units.py evaluate review/harmonize_sample.csv [--llm | --stored] [--scored-out scored.csv]`. Use `--stored` for a `--by method` sample: it scores the values in `map_unit`, the ones the sample was drawn on, without calling the LLM. With the strata file the output adds per-stratum rates and population-weighted rates over all answered units and over the accepted ones, and the targets use the weighted rates. Targets: GeoMaterial exact ≥ 0.85, age-interval overlap ≥ 0.90.
- Answers to the issue's open questions:
  - GeoMaterial is granular enough for surficial units. It has till (sandy/silty/clayey), ice-contact/outwash (coarse/fine), loess and dune sand.
  - Anthropogenic units (fill, mine waste, disturbed ground) map to `"Made" or human-engineered land`, with age "Historical" (0.0005–0 Ma by convention).

### Unit groups across neighboring sheets (issue #220)

`rocktalk/units/group_units.py` groups one publisher's occurrences of the same unit across neighboring sheets: same code, nearby bbox, and identical or near-identical text or agreeing names, never the code alone. `docs/unit_groups.md` has the rules, the labeled sample and the results.

- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/026_unit_group.sql` (`unit_group`, `unit_group_member`, `unit_pair_verdict`; fresh DBs get them from `schema.sql`)
- [ ] `uv run python rocktalk/units/group_units.py run --all` (about a minute), then `group_units.py report`
- [ ] After any re-ingest, new PDF/OCR rows or a harmonize pass: `group_units.py run --publisher P` (or `--dataset-id`), then #221's `canonical_units.py run --publisher P`. This is the last step of every per-source "Applying to the live DB" list.
- [ ] Review: `run --dry-run --pairs-csv review/unit_pairs.csv` lists every candidate pair with its link and outcome. Write verdicts (`same_text`, `same_unit`, `different_unit`, `clear`) into a CSV keyed on both occurrences, load them with `group_units.py apply-review`, and rerun the publisher.
- [ ] Evaluation: `group_units.py evaluate` scores `rocktalk/units/unit_group_labels.csv`; `group_units.py sample` draws a fresh stratified sample into `review/`.

### Canonical descriptions per unit group (#221)

A unit group (#220) joins one map unit's occurrences across neighboring sheets. Members whose texts are the same or nearly the same share a text variant. `rocktalk/units/canonical_units.py` picks one copy per variant to stand for it, using the rules in `rocktalk/units/canonical.py`:

1. a reviewer's choice;
2. source tier: structured tables (GeMS DMU, lookup table, attribute, FGDC), then PDF text, then OCR;
3. text quality: junk words (run together by PDF extraction, misread by OCR) against a word list of the structured descriptions, defects (broken hyphenation, soft hyphens, a lost `±`, `i50` for `150`, a heading left in), a start or end cut mid-sentence, and length against the longest copy;
4. the medoid;
5. the newest publication.

Copies still tied are the same text, and the lowest dataset id wins. Each pick records its reason. A `same_unit` group keeps each variant's own text, and one variant's canonical row labels the group (`unit_group.canonical_map_unit_id`). `map_unit` is never changed. `map_unit_canonical` gives each grouped occurrence its own row, its variant's canonical row, and one set of harmonised values: the canonical row's, unless the member's own value is `source` or `manual`.

- [ ] Existing DBs, after 026: `psql "$CONNECTION_STRING" -f rocktalk/migrations/027_unit_canonical.sql` (fresh DBs get it from `schema.sql`).
- [ ] `uv run python rocktalk/units/canonical_units.py run --all` straight after `group_units.py run`, then `report`. Acceptance: `coverage.multi_copy_without_pick` is 0, so every variant with two or more copies has a pick and a reason.
- [ ] Keep it current: a re-ingest nulls the picks' `map_unit` ids, and a `group_units.py run --publisher P` rebuild drops that publisher's picks. Until the next run, the view falls back to each occurrence's own row. Rerun `canonical_units.py run --publisher P` after `group_units.py`, scoped the same way. `report` counts stale picks (`picks_stale`).
- [ ] Conflict report: `report --conflicts-csv review/canonical_conflicts.csv`. It lists groups whose members' lithology (`geomaterial_std`, and two hierarchy levels as `lithology_coarse`) or age intervals disagree, by publisher. `*_in_variant` counts disagreements inside one text variant. Those are copies of one text that `harmonize_units.py` labelled differently, and the `resolved_*` columns show how many remain after the shared values. The only remaining ones should be members' own `source` or `manual` values.
- [ ] Review: `review --out review/canonical_review.csv` lists the copies of every variant whose copies differ, canonical first. To choose another copy, put `x` in `manual_canonical`, or `-` to clear a choice. Then run `apply-review review/canonical_review.csv`, which stores the choice per occurrence (`unit_canonical_choice`) and re-picks those groups.
- [ ] Hand check: `sample --n 50` draws variants whose copies differ, 30% OCR, 50% PDF, 20% structured. Mark `pick_ok` y or n on each canonical row (is it the cleanest, most complete copy?), then run `evaluate review/canonical_sample.csv`. Target: ≥ 0.90. The rules were tuned on neighbor pairs at similarity ≥ 0.8 from the live DB on 2026-11-24, before #220's groups existed. The first tuning round scored 47/50, the held-out round 39/45, and an untouched sample of PDF and structured variants 39/40. Every OCR variant whose copies differ (25) was used in tuning.
- `numbers_differ` marks variants whose copies state different numbers (591 of 3,082 candidate variants, e.g. UGS `Qmc` "30 feet" vs "20 feet"). The canonical text may not fit every sheet there.

## 6. API + map (steps 7–8)

- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/016_api_key.sql` (`api_key`; fresh DBs get it from `schema.sql`)
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/022_app_user.sql` before deploying #188 (`app_user`, `api_key.user_id`, and INSERT on `app_user` for `rocktalk_api`; fresh DBs get it from `schema.sql`). Then apply Terraform for the Cognito user pool and deploy: `docs/deploy.md`, "Login"
- [x] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/019_map_unit_doc_text.sql` (`doc_text` description source for Word units documents, #29; fresh DBs get it from `schema.sql`). Then run `csd_units.py --all` as in `docs/sources/nebraska_csd.md`.
- [ ] `uv run python rocktalk/ops/api_keys.py create "laptop"` for an API key (printed once). Every data endpoint wants it in the `X-API-Key` header, or a login token from `rocktalk/ops/login.py` as `Authorization: Bearer`
- [ ] `uv run uvicorn rocktalk.api.main:app --reload` (from the repo root)
- [ ] `curl -H "X-API-Key: $KEY" 'http://localhost:8000/report?minx=-111.95&miny=33.40&maxx=-111.85&maxy=33.49'` — expect non-empty datasets over Phoenix, with feature counts and unit codes but no geometry. Boxes over `REPORT_SUMMARY_MAX_AREA_KM2` (250,000 km²) get a 400, and `POST /reports` (#185) runs the same report as a job; with `&geometry=true` the features come back too, and the cap is `REPORT_MAX_AREA_KM2` (1,000 km²)
- [ ] Run the web app (`web/README.md`) and sign in: geology draws from the tiles (below). Draw a bbox and confirm the datasets list renders and its maps stand out; click a polygon for its unit and attributes

### Map tiles and sorted parquets (#101)

The map draws every polygon from one PMTiles archive instead of GeoJSON from the API, and the API answers questions about them: `/report` returns counts and unit codes, `/features/at` the attributes under a click, `/units/{id}/extent` where to zoom. Highlighting a unit or a report's datasets is a style filter on the tiles' `dataset_id` and `unit_code`.

- [x] Sort the existing feature parquets once: `uv run python rocktalk/ingest/sort_feature_parquets.py --dry-run`, then without `--dry-run`. Done on the live bucket 2026-11-19: 1,542 parquets, 6.10 GB → 5.75 GB, 2,130 row groups, 8 minutes, no conflicts. It rewrites each parquet Hilbert-sorted, with a `bbox` covering column and ~8 MB row groups (`rocktalk/ingest/feature_parquet.py`), checks the rows are the same, and uploads it only if the object hasn't changed since it was read (S3 `If-Match`). Parquets that already have the column are skipped, so re-run it after a branch with the old ingester re-ingests anything. `ingest_features.py` writes the new layout itself. The API reads both layouts: a file without the column is found on the first query that names it and read without the row-group filter
- [ ] Install tippecanoe, a system binary rather than a Python dependency: `apt install tippecanoe` (Ubuntu 24.04+; 2.49 was used here) or build github.com/felt/tippecanoe
- [x] Build and upload the tiles: `uv run python rocktalk/publish/build_tiles.py --upload` (first build uploaded 2026-11-19, with the since-retired `--cache-dir`). It reads every ingested dataset's parquet from S3 and its map units from Postgres, writes GeoJSONSeq, runs tippecanoe, and uploads `s3://$BUCKET_NAME/tiles/features.pmtiles`, which CloudFront serves at `/tiles/features.pmtiles` (#183; the API proxied it until then). The parquets come through the shared S3 cache (`rocktalk/s3_cache.py`), so a rebuild downloads only those whose ETag changed. Try `--bbox=-73.6,41.2,-69.9,42.9 --out ma.pmtiles` first (13 datasets, 233k polygons, 4 minutes, 346 MB); serve a local build with `TILES_PATH=ma.pmtiles uv run uvicorn rocktalk.api.main:app`
- [ ] Rebuild after each ingest batch and after `harmonize_units.py` runs (the colours come from it). Every build is a full one; the corpus only grows
- [x] The instance role needs `s3:GetObject` on `tiles/*` (`terraform/iam.tf`): applied 2026-11-19 (state serial 34)
Measured on 2026-11-19 (32-core workstation, parquets already cached locally):

| | |
|---|---|
| Input | 1,542 ingested datasets, 1,505 with polygons; 3,081,669 polygons, 44,921 distinct unit codes |
| Reading parquets and units, writing GeoJSONSeq | 93 s (12 parallel reads); 18.6 GB of GeoJSONSeq on scratch disk. A cold cache downloads the 5.75 GB of parquets first |
| tippecanoe | 28.5 min (1,710 s); the build peaked at 19.5 GB RSS |
| Total | 30 min |
| Output | `features.pmtiles`, 1,205 MB; about 600,000 tiles to z12 (447,000 at z12) |
| Largest tiles | 486 KB, under tippecanoe's 500 KB limit. Only 20 tiles pass 400 KB: low zooms over the national compilations, northeastern Minnesota (the Lake and Cook County atlases), and the misplaced Hennepin/Brown County cross sections below |
| Upload | 12 s |
| Colour coverage | 983,300 polygons (32%) have a GeoMaterial key and 958,944 (31%) an age: only 544 of the 1,259 datasets with map units have been through `harmonize_units.py`. The map draws the rest in one grey, with their unit boundaries, until a harmonize run and a rebuild. 2,061,270 polygons (67%) have a unit code |

Found while checking the tiles: the Hennepin and Brown County atlas `[Part A]` datasets (`881df59e…`, `bf4cacfa…`) hold cross-section lithology polygons (`lixpy_cwi`, `lixpy_xslns`), drawn in section coordinates, so they land within 0.03° of the equator at -97.5°. Hennepin's are 193k polygons. Both are on #142's re-ingest list, which replaces them with map layers; rebuild the tiles after that run. 6 ingested US datasets have extents reaching south of 15°N, worth the same check.

Answers to #101's open questions:

- **Overlapping datasets.** Per-scale minzooms are enough so far. On Massachusetts (the statewide 1:24k map under 1:1M and 1:5M compilations) the largest tile is 484 KB at z3–z4 and 304 KB at z10, under tippecanoe's 500 KB limit, with `--coalesce-smallest-as-needed` as the fallback. No separate surficial/bedrock layers were needed.
- **The California State Waters sediment-thickness model** (925,882 polygons) is no longer ingested: #87's layer selection skips it (`status = 'skipped'`).
- **Serving.** The bucket stays private. Since #183, CloudFront serves `/tiles/*` from it through origin access control, cached and without an API key, on the same domain as the API, so no CORS is needed. Before that the API proxied each range to S3 behind the key; its `/tiles` route now serves development only (`rocktalk/api/tiles.py`, docs/deploy.md, Map tiles).
- **Property set.** The tiles carry `geomaterial_key` and the age interval, so the map can colour by lithology or age. That ties a rebuild to harmonize runs, which a full rebuild handles.
- [ ] **Performance target**: 10km × 10km dense bbox, <2s cold / <1s warm. If not met:
  - Check DuckDB query plan — is it scanning all parquets or just candidates?
  - Consider partitioning parquets by state or H3 cell
  - Only then reach for PostGIS

## 7. Classification refinement (step 9)

- [ ] Review `SELECT title, series, classification FROM dataset WHERE classification='surficial'` — look for false positives
- [ ] Refine regexes in `backfill_datasets.py:classify()` or write a one-off update script
- [ ] Re-run on existing rows (the backfill script only INSERTs; an UPDATE pass is needed separately)

## 8. Open decisions (from plan §"Open decisions")

- [x] Deployment target for the API: Docker on an EC2 instance in us-east-1, the same region as Crunchy Bridge and the bucket, behind Caddy, at rocktalk.gtfscast.com. `terraform/` creates the AWS side, and `deploy-api.yml` deploys on push to `main`. Runbook: `docs/deploy.md`
- [x] Whether `/report` should truncate large `attrs` blobs and expose them via a per-feature detail endpoint: since #101 `/report` returns counts and unit codes unless `geometry=true`, and `/features/at` returns one point's features with their `attrs`
- [x] Whether to split `dataset` into one-row-per-layer: a publication with both a surficial and a bedrock map of one area (County Atlas Part A) now gets a second dataset row for the map the selection passes over (`detect_schema._companion()`, `source_layer` `theme=bedrock`). Both layers must be named for their theme; other layers still share one row
- [ ] Re-ingest the records whose packages name both maps so the companion rows are written (about 25, mostly MGS County Atlases; `--reingest --dataset-id ...`), then harmonize and rebuild tiles. Dry-run first with `--local`: MGS C-6 Dakota County's `bgpg.shp` has no CRS and needs a `manual_crs.csv` row, like its `sgpg.shp`
- [ ] Bedrock theme: existing DBs first need `psql "$CONNECTION_STRING" -f rocktalk/migrations/035_ngmdb_item_themes.sql` (`ngmdb_item.themes`; `ingest_features.py` reads it for every dataset, so apply it before the next ingest). Then `seed_ngmdb_items.py` adds the 2,693 bedrock-only entries (and 15 new surficial ones) and tags the 2,385 already there; the spider, `resolve_links.py`, `download_worker.py`, `backfill_datasets.py` and `ingest_features.py` pick the new rows up as they do any others. Run the downloads and the ingest on the batch runner. The new entries by publisher: USGS 657, Kentucky GS 649, Tennessee Division of Geology 324 (no resolver yet), West Virginia GES 136; 50 of their 61 publishers already have records
- [ ] A dataset of an entry tagged with one theme gets that classification at backfill; the rows backfilled before the tags keep the title's guess. Whether to reclassify them from the tags is not decided: 1,408 of the entries seeded so far are tagged with both themes, where the title still decides

### Source use terms (#182)

Before charging for anything, every served dataset needs a terms class. Method, classes and results: `docs/data_terms.md`.

- [x] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/025_source_terms.sql` (`metadata_terms`, `publisher_terms`, `dataset_terms`; fresh DBs get them from `schema.sql`). Applied live 2026-11-22
- [ ] After each ingest batch: `uv run python rocktalk/publish/source_terms.py extract --publisher P` (or `--dataset-id`), then `classify` and `report`. `extract` skips files it has read; zip members are read with Range requests, and other archives over `--max-download-mb` (50) are recorded as unread
- [ ] After editing `rocktalk/publish/publisher_terms.csv`: `source_terms.py load-publishers && source_terms.py classify`
- [ ] A batch-runner pass with `ROCKTALK_IN_AWS=1 ... extract --max-download-mb 4000` reads the archives the workstation pass left unread
- [x] Record a decision for each restricted publisher in `publisher_terms.csv` (done 2026-11-22: Vermont `permitted`, 13 `ask_permission`). Email drafts and contacts: `docs/permission_requests.md`
- [ ] As publishers answer, set `decision` to `permitted` or `drop`, then `load-publishers && classify`

## 9. Things deliberately skipped

- **Thin test suite.** Only the link resolvers are covered (`uv run pytest`, offline). Add coverage for the rest once shapes stabilize.
- **No CI.** Fine for now; revisit before more than one person is committing.
- **No per-user usage tracking or quotas.** Login tokens and API keys (`rocktalk/api/auth.py`, `docs/deploy.md`) gate every data endpoint, but nothing records who made a request (#189).
- **No rate limiting / caching on `/report`.** Without geometry it answers state-sized boxes with counts (25 KB over Massachusetts). Report jobs (`POST /reports`, #185) run the same report on Lambda and reuse an identical report's result. With `geometry=true` it rejects boxes over `REPORT_MAX_AREA_KM2` (1,000 km² by default), but a box under that cap over dense data can still be 70 MB.
