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

- [ ] `uv run python rocktalk/seed_ngmdb_items.py` to fill `ngmdb_item` (the spider's seed list; ~2,386 rows)
- [ ] `cd rocktalk && uv run python run_spiders.py` to refill `page`, `link`, `metadata`
- [ ] `uv run python rocktalk/match_mdeq_catalog.py` to link the 4 MDEQ records that only point at the shared Open-File Reports listing (OF-320–323) to their own publication posts (#37). Run before `resolve_links.py`.
- [ ] `uv run python rocktalk/match_fgs_catalog.py` to link the 69 Florida Geological Survey records (67 share a floridadep.gov login wall) to their files on `publicfiles.dep.state.fl.us` by series number, plus the MS146 ArcGIS layer (#25). Run before `resolve_links.py`.
- [ ] `uv run python rocktalk/resolve_links.py` to turn outbound links into `filereference` rows (`status='pending'`). The spider no longer writes `filereference` itself, so this is required.
- [ ] `uv run python rocktalk/download_worker.py` to pull archives into S3 (`filereference.status='downloaded'`)

## 3. Catalog backfill (step 2)

- [ ] `uv run python rocktalk/backfill_datasets.py`
- [ ] Sanity check: `SELECT count(*), classification FROM dataset GROUP BY classification;` — expect ~2,305 rows based on prior scrape

## 4. Feature ingestion (steps 3–5) — smoke test first

- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/009_map_unit.sql` (adds `map_unit`, `map_unit_best`, `dataset.schema_family`; fresh DBs get it from `schema.sql`)
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/010_triage_status.sql` (triage statuses in `page.resolve_status`, `page.resolve_http_status` / `resolve_evidence_url`, `filereference.failure_status`, `record_status`, view `record_triage`; fresh DBs get it from `schema.sql`). It clears old `error` / `unobtainable` page statuses so the next `resolve_links.py` run classifies them
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/011_map_unit_search.sql` (`pg_trgm`, generated `map_unit.description_tsv` + GIN, trigram index on `map_unit.name`, `map_unit_source_rank()`, and `map_unit_best` re-created on top of it; backs `GET /units`, issue #11). The `ALTER TABLE ... ADD COLUMN ... STORED` rewrites `map_unit`, so run it before bulk-loading units if you can

### Triage: dead links, blocks, shared pages (issue #9)

`resolve_links.py` records why a page gave no files in `page.resolve_status` / `resolve_error` (dead link, WAF block, login wall, store, robots.txt, deleted ArcGIS item, ...) and skips those pages on later runs (`--recheck` to retry). Shared pages (linked by ≥3 records, or hand-listed in `resolve_links.GENERIC_URL_PATTERNS`) are fetched only to diagnose them and never get `generic_html` files; catalog resolvers record per-record matches in `catalog_match`.

- [ ] After downloads: `uv run python rocktalk/triage_status.py load-manual` (hand-researched statuses in `rocktalk/triage_manual.csv`: WVGES price-list records, MA ScholarWorks relocation), then `triage_status.py rollup`, then `triage_status.py report`
- [ ] Acceptance: `SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged';` is 0, and the report's "generic_html files from shared pages" is 0 (`triage_status.py purge-shared-generic --yes` removes any from earlier runs)
- [ ] Debug one URL without the DB: `uv run python rocktalk/triage_status.py probe <url>`
- [ ] Dry-run on a local archive first (no DB/S3): `uv run python rocktalk/ingest_features.py --local path/to/archive.zip` prints the detected schema family, chosen polygon layer, DMU row count and bbox

- [ ] Pick **one** known shapefile-backed dataset, run ingester, manually verify:
  - parquet written to `s3://$BUCKET/features/dataset_id=<id>/part.parquet`
  - `dataset.bbox_*` matches `ogrinfo -so` extent
  - `dataset.feature_count` matches `ogrinfo` count
- [ ] Then run full pass: `uv run python rocktalk/ingest_features.py`
- [ ] Investigate the `failed` pile — patterns likely fall into: missing CRS, corrupt zips, exotic formats, oversized files, and timeouts (`last_error` starting `timeout:`: reading the files took longer than `--timeout`, 10 min by default). Decide per-bucket whether to fix code or leave skipped.
- [ ] Re-ingest datasets that got a reference or point/line layer before #87 (County Atlas PLS grids, QDI/CWI points, cross sections, lakes, annotation; Indiana PLSS grids; e00 `ARC`/`LAB`): reset them to `status='pending', attempts=0`. A successful re-ingest replaces the dataset's ingester-sourced `map_unit` rows, `feature_unit_codes` and a `unit_column` the new layer lacks; a dataset that now has no polygon layer goes to `skipped`

Layer selection without a detected schema family (#87): only polygon layers qualify, reference layers (PLS grids, well data, cross sections, link hotspots, annotation, labels, and cultural/hydrographic layers without a geology name) are never chosen, and the layer name ranks ahead of the container kind: surficial geology > other geology / aquifer units > generic polygon > anything else (derived maps such as depth to bedrock, bedrock topography and sand models count as "anything else"). Then gdb > gpkg > loose shapefiles > e00, then polygon count.

### Known risks in the ingester that will surface here

- **geopandas `to_parquet` geom encoding**: the API assumes `geom` is queryable by DuckDB spatial directly. If geopandas writes WKB, the API's `ST_Intersects(geom, ...)` needs `ST_GeomFromWKB(geom)`. Check first query; adjust `rocktalk/api/main.py:_features_for` if needed.
- **attrs JSON size**: large attribute tables (e.g., detailed soil polygons) will bloat parquet. If this hurts query perf, revisit the "single JSON blob" decision and promote common columns to typed cols.
- **`.gdb` directory handling**: OpenFileGDB driver requires GDAL ≥3.4. Older pyogrio wheels may fall back to ESRI's proprietary driver (not bundled) and fail on FileGDB.

## 5. Unit-column tagging (step 6)

- [ ] `uv run python rocktalk/tag_unit_columns.py` (auto pass)
- [ ] `uv run python rocktalk/tag_unit_columns.py --review` for ambiguous rows
- [ ] Spot-check: pick 5 datasets, confirm `unit_column` value is actually the map unit label

### Unit join coverage (#7)

- [ ] Apply `rocktalk/migrations/012_unit_join_coverage.sql`
- [ ] `uv run python rocktalk/unit_coverage.py --refresh` once: backfills `feature_unit_codes` for datasets ingested before 012 and renormalises existing `map_unit` codes (they were trim-only)
- [ ] `uv run python rocktalk/unit_coverage.py --unmatched` (or `GET /coverage`, served with `ENABLE_COVERAGE_ENDPOINT=1`): per-dataset match and description rates. Every source issue reports this as its acceptance metric

### Descriptions from PDFs and scans (#6)

`rocktalk/extract_pdf_dmu.py` reads the map-sheet legend or pamphlet DMU of datasets whose descriptions exist only in a PDF or a scan (archetypes B and C) and writes `map_unit` rows with `description_source` `pdf_text`, `pdf_ocr` or `llm_extracted`, and `source_locator` = `{filereference_id, page, bbox, match_method, verified}`. Codes are checked against the dataset's feature codes (B) or kept unverified (C). Rows below 0.7 confidence are written and also appended to `review/pdf_dmu_queue.csv`.

- [ ] OCR needs the `tesseract` binary (`apt install tesseract-ocr`) and the `ocr` dependency group, so run the commands below with `uv run --group ocr`. Without `ocrmypdf` the run stops at once; `--no-ocr` runs anyway and logs datasets whose only documents are scans as `needs_ocr`, which the next run retries.
- [ ] Dry run on a few datasets first: `uv run --group ocr python rocktalk/extract_pdf_dmu.py --all --limit 20 --dry-run`. It prints per-dataset coverage and writes nothing.
- [ ] Full run, rules only: `uv run --group ocr python rocktalk/extract_pdf_dmu.py --all`. Candidates are datasets with a downloaded PDF/image sibling and no description from GeMS, lookup tables, attributes or metadata (`--include-described` adds those). Each dataset is logged to `review/pdf_dmu_runs.jsonl`, and a rerun skips logged datasets (`--redo` to redo them), so a stopped run resumes. Errors and `needs_ocr` datasets are retried, and an `--llm` run also retries datasets that an earlier rules-only run (or one out of LLM budget) left under the LLM thresholds. Per dataset it tries up to `--max-docs 5` siblings (pamphlet/text/plate names first, skipping files over `--max-mb 200`) and keeps the one that matches the most codes.
- [ ] Optional LLM pass for layouts the rules miss: add `--llm auto --llm-backend claude-code` (or `api`). `auto` asks only when the rules leave the best document under 90% code coverage (B) or under 3 units (C), with one request per dataset, on its best document. The model gets the lines with their boxes and returns line ids, so descriptions are verbatim PDF text. Codes outside the feature set are rejected, and codes it inferred because the legend box was unreadable land in the review queue. `--llm-max-usd` (default 5) caps the run's spend; the run output reports `llm_usd`.
- [ ] Single files: `uv run --group ocr python rocktalk/extract_pdf_dmu.py sheet.pdf --gis Jolly.gdb --layer Jolly_Geology --code-col Formation_Symbol --name-col Formation_Name --out units.json`.
- Acceptance checks against the issue's test PDFs: `DMU_TEST_PDF_DIR=<dir> uv run pytest tests/test_extract_pdf_dmu.py` (layout in the test file).
- [ ] After the run: `harmonize_units.py run` picks up the new rows, and `unit_coverage.py` shows the description rate going up.

### Lithology and age harmonisation (issue #12)

`rocktalk/harmonize_units.py` gives every `map_unit` row a GeMS GeoMaterial term (`geomaterial_std`) and an age interval in Ma (`age_max_ma` / `age_min_ma` plus the interval names). Each value records its method (`source|rule|llm|manual`), a 0–1 score, and the evidence that decided it. The source columns (`geomaterial`, `age_text`) are left as ingested.

- Vocabularies live in `rocktalk/harmonize/vocab/`:
  - `geomaterial_dict.csv`: the GeMS tools' `GeoMaterialDict`, 101 terms.
  - `geomaterial_crosswalk.csv`: legacy GeMS terms and NCGMP09 GeneralLithology terms. Add rows as `report` surfaces new values.
  - `geologic_time.csv`: the ICS 2023/09 chart down to stages (Ordovician to Neogene), plus Tertiary, USGS Precambrian W/X/Y/Z, Wisconsinan/Illinoian, North American regional stages (Desmoinesian, Wolfcampian, Chesterian, ...; bounds are approximate ICS correlations) and Historical.
- Age sources, best first: the age field (misspelt interval names are matched there), the unit name, a description parenthetical that holds only an age ("Morrison Formation (Upper Jurassic)"), "Historical" for `"Made" or human-engineered land`, and the unit-code prefix. Code prefixes that agree with the age field on 95%+ of units (Q, T, K, J, TR, Z, IP, pC and any two-symbol run such as QT; 98.5% together) score 0.5 and clear review; single letters other conventions reuse (M, P, O, C, D, S, W, X, Y) score 0.3 and stay in it. Water and unmapped areas never go to review for a missing age.
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/014_harmonize_map_unit.sql` (fresh DBs get it from `schema.sql`)
- [ ] `uv run python rocktalk/harmonize_units.py run` runs the rules only, on rows not yet harmonised. Use `--redo` to recompute everything except `manual` values, or `--dry-run` to write nothing.
- [ ] `uv run python rocktalk/harmonize_units.py report`. Acceptance: `gems_passthrough.rate` ≥ 0.95. `gems_values_not_in_vocab` and `top_unparsed_age_text` show what to add to the crosswalk and the time vocab (`top_unparsed_age_text` counts age fields whose age came from a fallback too).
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

## 6. API + map (steps 7–8)

- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f rocktalk/migrations/016_api_key.sql` (`api_key`; fresh DBs get it from `schema.sql`)
- [ ] `uv run python rocktalk/api_keys.py create "laptop"` for an API key (printed once). Every data endpoint wants it in the `X-API-Key` header
- [ ] `uv run uvicorn rocktalk.api.main:app --reload` (from the repo root)
- [ ] `curl -H "X-API-Key: $KEY" 'http://localhost:8000/report?minx=-111.95&miny=33.40&maxx=-111.85&maxy=33.49'` — expect non-empty datasets over Phoenix. Boxes over `REPORT_MAX_AREA_KM2` (1,000 km²) get a 400
- [ ] Open `/map`, enter the key when it asks, draw a bbox, confirm datasets list renders and result geometries appear on the map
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
- [ ] Whether `/report` should truncate large `attrs` blobs and expose them via a per-feature detail endpoint (currently returns everything)
- [ ] Whether to eventually split `dataset` into one-row-per-layer (deferred; current schema supports it via `source_layer` column + partial unique index). Until then a publication with both a surficial and a bedrock map (County Atlas Part A) gets its surficial layer (#87)

## 9. Things deliberately skipped

- **Thin test suite.** Only the link resolvers are covered (`uv run pytest`, offline). Add coverage for the rest once shapes stabilize.
- **No CI.** Fine for now; revisit before more than one person is committing.
- **No per-key usage tracking or quotas.** API keys (`rocktalk/api_keys.py`, `docs/deploy.md`) gate every data endpoint, but nothing records which key made a request.
- **No rate limiting / caching on `/report`.** It rejects boxes over `REPORT_MAX_AREA_KM2` (1,000 km² by default), but a box under the cap over dense data can still be 70 MB (#101).
