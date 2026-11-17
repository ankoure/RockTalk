# Next Steps

Implementation of the bbox report app is code-complete but **untested end-to-end**. This document tracks what's left before shipping.

## 1. Fresh DB + env

- [x] Fresh `ngmdb` schema in the `surficialgeology` database (legacy notebook tables — `ngmdb_item`, `ngmdb_item_xlink`, `crawl_metadata` — stay untouched in `public`)
- [x] Apply schema: `psql "$CONNECTION_STRING" -f ngmdb/schema.sql` (the URL's `options=-csearch_path%3Dngmdb,public` targets the `ngmdb` schema; `schema.sql` already includes migrations 001 and 002)
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f ngmdb/migrations/004_catalog_match.sql` (adds `catalog_match`, `filereference.catalog_key`, and the catalog filter on `dataset_file`; fresh installs get it from `schema.sql`)
- [ ] Existing DBs, after 004: `psql "$CONNECTION_STRING" -f ngmdb/migrations/005_dataset_file_catalog_key.sql` (`dataset_file` joins catalog files on `(resolver, catalog_key)`, so a catalog linked under several URLs, like OGS `ou.edu/ogs` and `ou.edu/ogs/maps/ogq`, still reaches every matched record)
- [ ] Apply `ngmdb/migrations/008_resolve_outcome.sql` to the existing DB (`page.resolved_url` / `resolve_chain` / `resolve_status`); fresh installs get it from `schema.sql`
- [x] `uv sync` (creates `.venv` from `pyproject.toml` / `uv.lock`; pyogrio wheels bundle GDAL 3.12 incl. OpenFileGDB on Linux x86_64)
- [ ] Fill in `.env` (copy `.env.example`): `CONNECTION_STRING`, `BUCKET_NAME`, `AWS_PROFILE` (or access keys), `AWS_REGION`

## 2. Repopulate upstream tables

- [ ] `uv run python ngmdb/seed_ngmdb_items.py` to fill `ngmdb_item` (the spider's seed list; ~2,386 rows)
- [ ] `cd ngmdb && uv run python run_spiders.py` to refill `page`, `link`, `metadata`
- [ ] `uv run python ngmdb/match_mdeq_catalog.py` to link the 4 MDEQ records that only point at the shared Open-File Reports listing (OF-320–323) to their own publication posts (#37). Run before `resolve_links.py`.
- [ ] `uv run python ngmdb/match_fgs_catalog.py` to link the 69 Florida Geological Survey records (67 share a floridadep.gov login wall) to their files on `publicfiles.dep.state.fl.us` by series number, plus the MS146 ArcGIS layer (#25). Run before `resolve_links.py`.
- [ ] `uv run python ngmdb/resolve_links.py` to turn outbound links into `filereference` rows (`status='pending'`). The spider no longer writes `filereference` itself, so this is required.
- [ ] `uv run python ngmdb/download_worker.py` to pull archives into S3 (`filereference.status='downloaded'`)

## 3. Catalog backfill (step 2)

- [ ] `uv run python ngmdb/backfill_datasets.py`
- [ ] Sanity check: `SELECT count(*), classification FROM dataset GROUP BY classification;` — expect ~2,305 rows based on prior scrape

## 4. Feature ingestion (steps 3–5) — smoke test first

- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f ngmdb/migrations/009_map_unit.sql` (adds `map_unit`, `map_unit_best`, `dataset.schema_family`; fresh DBs get it from `schema.sql`)
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f ngmdb/migrations/010_triage_status.sql` (triage statuses in `page.resolve_status`, `page.resolve_http_status` / `resolve_evidence_url`, `filereference.failure_status`, `record_status`, view `record_triage`; fresh DBs get it from `schema.sql`). It clears old `error` / `unobtainable` page statuses so the next `resolve_links.py` run classifies them
- [ ] Existing DBs: `psql "$CONNECTION_STRING" -f ngmdb/migrations/011_map_unit_search.sql` (`pg_trgm`, generated `map_unit.description_tsv` + GIN, trigram index on `map_unit.name`, `map_unit_source_rank()`, and `map_unit_best` re-created on top of it; backs `GET /units`, issue #11). The `ALTER TABLE ... ADD COLUMN ... STORED` rewrites `map_unit`, so run it before bulk-loading units if you can

### Triage: dead links, blocks, shared pages (issue #9)

`resolve_links.py` records why a page gave no files in `page.resolve_status` / `resolve_error` (dead link, WAF block, login wall, store, robots.txt, deleted ArcGIS item, ...) and skips those pages on later runs (`--recheck` to retry). Shared pages (linked by ≥3 records, or hand-listed in `resolve_links.GENERIC_URL_PATTERNS`) are fetched only to diagnose them and never get `generic_html` files; catalog resolvers record per-record matches in `catalog_match`.

- [ ] After downloads: `uv run python ngmdb/triage_status.py load-manual` (hand-researched statuses in `ngmdb/triage_manual.csv`: WVGES price-list records, MA ScholarWorks relocation), then `triage_status.py rollup`, then `triage_status.py report`
- [ ] Acceptance: `SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged';` is 0, and the report's "generic_html files from shared pages" is 0 (`triage_status.py purge-shared-generic --yes` removes any from earlier runs)
- [ ] Debug one URL without the DB: `uv run python ngmdb/triage_status.py probe <url>`
- [ ] Dry-run on a local archive first (no DB/S3): `uv run python ngmdb/ingest_features.py --local path/to/archive.zip` prints the detected schema family, chosen polygon layer, DMU row count and bbox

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

### Unit join coverage (#7)

- [ ] Apply `ngmdb/migrations/012_unit_join_coverage.sql`
- [ ] `uv run python ngmdb/unit_coverage.py --refresh` once: backfills `feature_unit_codes` for datasets ingested before 011 and renormalises existing `map_unit` codes (they were trim-only)
- [ ] `uv run python ngmdb/unit_coverage.py --unmatched` (or `GET /coverage`): per-dataset match and description rates. Every source issue reports this as its acceptance metric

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

- **Thin test suite.** Only the link resolvers are covered (`uv run pytest`, offline). Add coverage for the rest once shapes stabilize.
- **No CI.** Fine for now; revisit before more than one person is committing.
- **No auth on the API.** Assumes it runs behind a trusted network or gets auth bolted on at deploy time.
- **No rate limiting / caching on `/report`.** A single large-bbox query over the full US will be slow and there's nothing stopping it.
