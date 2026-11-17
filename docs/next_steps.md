# Next Steps

Implementation of the bbox report app is code-complete but **untested end-to-end**. This document tracks what's left before shipping.

## 1. Fresh DB + env

- [x] Fresh `ngmdb` schema in the `surficialgeology` database (legacy notebook tables — `ngmdb_item`, `ngmdb_item_xlink`, `crawl_metadata` — stay untouched in `public`)
- [x] Apply schema: `psql "$CONNECTION_STRING" -f ngmdb/schema.sql` (the URL's `options=-csearch_path%3Dngmdb,public` targets the `ngmdb` schema; `schema.sql` already includes migrations 001 and 002)
- [x] `uv sync` (creates `.venv` from `pyproject.toml` / `uv.lock`; pyogrio wheels bundle GDAL 3.12 incl. OpenFileGDB on Linux x86_64)
- [ ] Fill in `.env` (copy `.env.example`): `CONNECTION_STRING`, `BUCKET_NAME`, `AWS_PROFILE` (or access keys), `AWS_REGION`

## 2. Repopulate upstream tables

- [ ] `uv run python ngmdb/seed_ngmdb_items.py` to fill `ngmdb_item` (the spider's seed list; ~2,386 rows)
- [ ] `cd ngmdb && uv run python run_spiders.py` to refill `page`, `link`, `metadata`
- [ ] `uv run python ngmdb/resolve_links.py` to turn outbound links into `filereference` rows (`status='pending'`). The spider no longer writes `filereference` itself, so this is required.
- [ ] `uv run python ngmdb/download_worker.py` to pull archives into S3 (`filereference.status='downloaded'`)
- [ ] Existing DBs: apply `ngmdb/migrations/004_triage_status.sql` (adds `page_status`, `record_status`, `catalog_entry`, `catalog_match`, `filereference.failure_status`, view `record_triage`; included in `schema.sql`)

### Triage: catalog pages, dead links, blocks (issue #9)

`resolve_links.py` now records why a page gave no files in `page_status` (dead link, WAF block, login wall, store, robots.txt, ...) and skips those pages on later runs (`--recheck` to retry). Shared pages (linked by ≥3 records, claimed by a catalog extractor, or hand-listed in `catalog_match.GENERIC_URL_PATTERNS`) never go through `generic_html`.

- [ ] `uv run python ngmdb/match_catalogs.py --unmatched-csv unmatched.csv` after `resolve_links.py` and before `download_worker.py`: parses the OGS OGQ, Indiana DNR aquifer, Maryland quadrangle and CGS preliminary catalogs, matches records (series → quad/county → fuzzy title) and gives each matched record its own `filereference` rows. Expected match rates (2026-11-17): OGS 76/76, Indiana 90/90, MD 19/20, CGS 104/106; the 3 misses are in the CSV for manual review
- [ ] After downloads: `uv run python ngmdb/triage_status.py load-manual` (hand-researched statuses in `ngmdb/triage_manual.csv`: WVGES price-list records, MA ScholarWorks relocation), then `triage_status.py rollup`, then `triage_status.py report`
- [ ] Acceptance: `SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged';` is 0, and the report's "generic_html files from shared/catalog pages" is 0 (`triage_status.py purge-shared-generic --yes` removes any from earlier runs)
- [ ] Debug one URL without the DB: `uv run python ngmdb/triage_status.py probe <url>`

## 3. Catalog backfill (step 2)

- [ ] `uv run python ngmdb/backfill_datasets.py`
- [ ] Sanity check: `SELECT count(*), classification FROM dataset GROUP BY classification;` — expect ~2,305 rows based on prior scrape

## 4. Feature ingestion (steps 3–5) — smoke test first

- [ ] Pick **one** known shapefile-backed dataset, run ingester, manually verify:
  - parquet written to `s3://$BUCKET/features/dataset_id=<id>/part.parquet`
  - `dataset.bbox_*` matches `ogrinfo -so` extent
  - `dataset.feature_count` matches `ogrinfo` count
- [ ] Then run full pass: `uv run python ngmdb/ingest_features.py`
- [ ] Investigate the `failed` pile — patterns likely fall into: missing CRS, corrupt zips, exotic formats, oversized files. Decide per-bucket whether to fix code or leave skipped.

### Known risks in the ingester that will surface here

- **geopandas `to_parquet` geom encoding**: the API assumes `geom` is queryable by DuckDB spatial directly. If geopandas writes WKB, the API's `ST_Intersects(geom, ...)` needs `ST_GeomFromWKB(geom)`. Check first query; adjust `ngmdb/api/main.py:_features_for` if needed.
- **attrs JSON size**: large attribute tables (e.g., detailed soil polygons) will bloat parquet. If this hurts query perf, revisit the "single JSON blob" decision and promote common columns to typed cols.
- **`.gdb` directory handling**: OpenFileGDB driver requires GDAL ≥3.4. Older pyogrio wheels may fall back to ESRI's proprietary driver (not bundled) and fail on FileGDB.

## 5. Unit-column tagging (step 6)

- [ ] `uv run python ngmdb/tag_unit_columns.py` (auto pass)
- [ ] `uv run python ngmdb/tag_unit_columns.py --review` for ambiguous rows
- [ ] Spot-check: pick 5 datasets, confirm `unit_column` value is actually the map unit label

## 6. API + map (steps 7–8)

- [ ] `uv run uvicorn ngmdb.api.main:app --reload` (from the repo root)
- [ ] `curl 'http://localhost:8000/report?minx=-112&miny=33&maxx=-111&maxy=34'` — expect non-empty datasets over Arizona
- [ ] Open `/map`, draw a bbox, confirm datasets list renders and result geometries appear on the map
- [ ] **Performance target**: 10km × 10km dense bbox, <2s cold / <1s warm. If not met:
  - Check DuckDB query plan — is it scanning all parquets or just candidates?
  - Consider partitioning parquets by state or H3 cell
  - Only then reach for PostGIS

## 7. Classification refinement (step 9)

- [ ] Review `SELECT title, series, classification FROM dataset WHERE classification='surficial'` — look for false positives
- [ ] Refine regexes in `backfill_datasets.py:classify()` or write a one-off update script
- [ ] Re-run on existing rows (the backfill script only INSERTs; an UPDATE pass is needed separately)

## 8. Open decisions (from plan §"Open decisions")

- [ ] Deployment target for the API (VM vs. Lambda) — affects DuckDB extension packaging
- [ ] Whether `/report` should truncate large `attrs` blobs and expose them via a per-feature detail endpoint (currently returns everything)
- [ ] Whether to eventually split `dataset` into one-row-per-layer (deferred; current schema supports it via `source_layer` column + partial unique index)

## 9. Things deliberately skipped

- **No test suite.** Nothing here is tested automatically. Add pytest coverage once shapes stabilize.
- **No CI.** Fine for now; revisit before more than one person is committing.
- **No auth on the API.** Assumes it runs behind a trusted network or gets auth bolted on at deploy time.
- **No rate limiting / caching on `/report`.** A single large-bbox query over the full US will be slow and there's nothing stopping it.
