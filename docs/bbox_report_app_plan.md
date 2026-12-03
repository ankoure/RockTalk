# Bounding-Box Report App — Plan

## Goal

Let a user draw a bounding box on a map and get back a report of what
every NGMDB-sourced vector dataset says about that area. No schema
harmonization across sources — each dataset speaks its own vocabulary;
the report shows each source's own labels and attributes side by side.

Read-only. No live editing by end users. Corpus is append-only: new
datasets arrive via the existing scrape/resolve/download pipeline.

## Architecture in one picture

```
  ┌────────────────────────────────────────────────────────────┐
  │                        S3 data lake                         │
  │  raw/<checksum>/<basename>           (originals, untouched) │
  │  features/dataset_id=<uuid>/part.parquet   (GeoParquet)     │
  └────────────────────────────────────────────────────────────┘
            ▲                                     ▲
            │ ingester (1 parquet per dataset)    │ DuckDB read_parquet
            │                                     │
  ┌──────────────────────┐              ┌──────────────────────┐
  │  Postgres CATALOG    │◄─────────────┤   FastAPI service    │
  │  page                │  bbox filter │  GET /report?bbox=.. │
  │  filereference       │  narrows     │                      │
  │  dataset (+ bbox,    │  parquet     │  Map UI: MapLibre +  │
  │   unit_column_tag)   │  partitions  │  draw rectangle      │
  └──────────────────────┘              └──────────────────────┘
```

Two data stores, clear division of labor:

- **Postgres** — catalog. Small. Per-dataset metadata, overall bbox,
  unit-column tag, feature count, CRS, pointer to the parquet key.
  Also continues to host `page`, `metadata`, `link`, `filereference`,
  `crawlrun` from the scrape stack.
- **DuckDB + GeoParquet on S3** — the features themselves. One parquet
  file per dataset. DuckDB runs in-process in the API; no separate
  query service to operate.

## Query path (what happens on a bbox request)

1. API receives bbox `(minx, miny, maxx, maxy)` in EPSG:4326.
2. `SELECT id, s3_feature_key, unit_column, title, authors, scale,
   publication_date, source_url FROM dataset WHERE bbox && :bbox`
   in Postgres. Cheap — one row per dataset, indexed.
3. For the ~N matching datasets, DuckDB runs
   `SELECT dataset_id, unit_label, attrs, ST_AsGeoJSON(geom)
    FROM read_parquet(['s3://.../features/dataset_id=<id1>/part.parquet',
                       ...])
    WHERE ST_Intersects(geom, ST_GeomFromText(:bbox_wkt))`.
4. API groups features by `dataset_id`, joins back to the Postgres
   metadata for each group, renders JSON (or HTML) as a report.

## Schema additions (Postgres)

New migration file `rocktalk/migrations/002_dataset_catalog.sql`:

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE dataset (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    source_page_id UUID REFERENCES page(id) ON DELETE CASCADE,
    title TEXT,
    authors TEXT,
    publisher TEXT,
    series TEXT,
    publication_date INT,
    map_scale TEXT,
    source_url TEXT,
    -- Spatial extent: simple box in 4326, no PostGIS required.
    bbox_minx DOUBLE PRECISION,
    bbox_miny DOUBLE PRECISION,
    bbox_maxx DOUBLE PRECISION,
    bbox_maxy DOUBLE PRECISION,
    -- Pointer to the GeoParquet partition in S3.
    s3_feature_key VARCHAR(1024),
    feature_count BIGINT,
    source_crs VARCHAR(64),
    -- Name of the attribute column holding the map-unit code,
    -- if known. Used to surface a human-readable label in reports.
    unit_column VARCHAR(128),
    -- One of: 'surficial', 'bedrock', 'mixed', 'other'. Filtered
    -- from fact-page metadata; refined manually.
    classification VARCHAR(32),
    status VARCHAR(32) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','ingested','failed','skipped')),
    ingested_at TIMESTAMP,
    last_error TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_dataset_bbox ON dataset
    (bbox_minx, bbox_miny, bbox_maxx, bbox_maxy);
CREATE INDEX idx_dataset_classification ON dataset(classification);
CREATE INDEX idx_dataset_status ON dataset(status);
```

No PostGIS. Bbox overlap query uses plain inequality on four columns —
more than fast enough at ~2,305 rows.

## Ingester (new worker)

`rocktalk/ingest/ingest_features.py` — one dataset per pass, re-runnable.

1. Claim a `dataset` row with `status='pending'`.
2. Look up the source FileReference(s) in S3 (from
   `filereference.storage_key`). Download the archive, unzip if needed.
3. Enumerate vector layers with `pyogrio.list_layers()`. For each layer
   that has geometry:
   - Read with `pyogrio.read_dataframe()` into a GeoDataFrame.
   - Reproject to EPSG:4326 with `gdf.to_crs(4326)`.
   - Push all non-geometry columns into a single `attrs` struct column
     (or a JSON-encoded string column if DuckDB struct support is
     shaky for that particular column set).
   - Add `dataset_id`, `source_layer` columns.
4. If the dataset has multiple vector layers, concatenate them into
   one DataFrame with `source_layer` distinguishing them.
5. Write to GeoParquet with `gdf.to_parquet(..., schema_version='1.1.0')`
   → upload to `s3://<bucket>/features/dataset_id=<id>/part.parquet`.
6. Compute overall bbox from `gdf.total_bounds`; write back to the
   `dataset` row along with `feature_count`, `source_crs`,
   `s3_feature_key`, `status='ingested'`, `ingested_at`.
7. On any exception, mark `status='failed'` with `last_error`.

Parallelism: naive loop is fine at 2,305 datasets. If it's too slow,
wrap in `multiprocessing.Pool` keyed by dataset_id — no coordination
needed because each dataset writes one independent parquet.

Skip list (for now): rasters, ArcGIS services, non-vector files.
Those rows get `classification='other'` and stay `status='skipped'`.

## Unit-column tagging (optional but high-value)

A one-time pass per dataset to populate `dataset.unit_column`:

- Heuristic first: look for attribute columns named `MapUnit`,
  `UNIT_CODE`, `PTYPE`, `SYMBOL`, `UNIT`, `UNITNAME`. If exactly one
  match, set it.
- Remainder: show the column list + first 5 unique values per column
  in a small review UI (or CLI prompt) and accept a confirmation.
  Expect ~40 hours of human time across the corpus.

When `unit_column` is set, the API can project that column as
`unit_label` in query results and the report becomes legible
("Qal") instead of a raw attribute blob.

## API service (`rocktalk/api/`)

Minimal FastAPI:

```
GET /report?minx=&miny=&maxx=&maxy=&classification=surficial
    → JSON: { datasets: [ { id, title, authors, scale, source_url,
                             feature_count_in_bbox, features: [...] } ] }

GET /map
    → static HTML with MapLibre GL JS + mapbox-gl-draw rectangle tool.
      Submits bbox to /report, renders grouped results.
```

DuckDB stays resident in the FastAPI process; `httpfs` + `spatial`
extensions loaded at startup. One prepared parameterized query
reused across requests.

## Build order

1. **Migration 002** — create `dataset` table.
2. **Backfill script** — walk `page` rows that have fact-page
   metadata, create one `dataset` row per, copy metadata across,
   set `classification` from title/series keywords.
3. **Ingester v1** — handles "easy" formats first: shapefile (`.shp.zip`),
   GeoPackage (`.gpkg`), GeoJSON. Covers probably 60–70% of the corpus.
4. **Ingester v2** — add File Geodatabase (`.gdb.zip`) via `pyogrio` /
   GDAL OpenFileGDB. That's most of the remainder.
5. **Ingester v3** — E00, KML/KMZ, MapInfo TAB. Long tail; accept
   per-format failures.
6. **Unit-column tagging** — heuristic pass + CLI for the rest.
7. **API v1** — `/report` endpoint, JSON only, no UI.
8. **Map UI** — MapLibre + draw rectangle, renders the report below
   the map.
9. **Classification refinement** — review the auto-classified
   `surficial` set; flip false positives/negatives.

Each step is independently useful.

## Verification

- After step 3: pick a known shapefile dataset, run the ingester, then
  in a Python REPL
  `duckdb.sql("SELECT count(*) FROM read_parquet('s3://.../part.parquet')")`
  — matches source feature count. `bbox_*` columns in `dataset`
  match `ogrinfo` extent.
- After step 7: for the bbox around the user's example publication
  (proddesc_97553 area), the `/report` endpoint returns a non-empty
  list of datasets and features with sane attrs.
- After step 8: draw a box over Arizona, see AZGS-sourced datasets
  show up grouped with their pamphlet titles and scales, each with
  a list of intersecting polygons labeled by unit code where tagged.
- Performance: a 10 km × 10 km bbox in a dense area should return
  in under 2 s cold, well under 1 s warm. If not, partition parquet
  files further (by state or H3 cell) before reaching for PostGIS.

## Open questions

- **Where does the API run?** A small VM with IAM role for S3 is
  simplest. Lambda works but DuckDB + httpfs cold start hurts.
- **Coordinate bookkeeping.** Some datasets ship in weird local CRSes.
  Record `source_crs` but always write parquet in 4326; keep an
  escape hatch to re-export in the native CRS if a user asks.
- **Attribute size.** A small number of datasets have giant attribute
  blobs (long descriptions per polygon). May want to truncate in
  `attrs` and surface full text on click rather than in the bbox list.
- **Raster story.** Out of scope here but plausible v2: for COGs,
  sample at the bbox centroid (or a small grid) and include the
  value in the report. Requires deciding what "what does this raster
  say about this area" means per layer.
