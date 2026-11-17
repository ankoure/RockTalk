-- 002_dataset_catalog.sql
-- Adds the Dataset catalog: one row per source Page that has fact-page metadata.
-- Spatial columns (bbox_*, feature_count, source_crs, s3_feature_key) are
-- populated later by the feature ingester. Starts one-row-per-page; the
-- ingester may split a row into siblings if a source archive contains
-- multiple geometry layers.

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

CREATE TABLE IF NOT EXISTS Dataset (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    source_page_id UUID NOT NULL REFERENCES Page(id) ON DELETE CASCADE,
    source_url VARCHAR(2048),

    title VARCHAR(1024),
    authors TEXT,
    publisher VARCHAR(512),
    series VARCHAR(512),
    publication_date VARCHAR(64),
    map_scale VARCHAR(64),

    classification VARCHAR(32) NOT NULL DEFAULT 'other'
        CHECK (classification IN ('surficial','bedrock','mixed','other')),

    bbox_minx DOUBLE PRECISION,
    bbox_miny DOUBLE PRECISION,
    bbox_maxx DOUBLE PRECISION,
    bbox_maxy DOUBLE PRECISION,

    feature_count BIGINT,
    source_crs VARCHAR(64),
    source_layer VARCHAR(255),
    unit_column VARCHAR(128),

    s3_feature_key VARCHAR(1024),

    status VARCHAR(32) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','ingested','failed','skipped')),
    last_error TEXT,
    attempts INT NOT NULL DEFAULT 0,

    ingested_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
);

-- Idempotent backfill: one row per page at creation time. Ingester-inserted
-- sibling rows (split by layer) carry source_layer, so the partial unique
-- index only covers backfill rows where source_layer IS NULL.
CREATE UNIQUE INDEX IF NOT EXISTS idx_dataset_source_page_backfill
    ON Dataset(source_page_id) WHERE source_layer IS NULL;

CREATE INDEX IF NOT EXISTS idx_dataset_bbox
    ON Dataset(bbox_minx, bbox_miny, bbox_maxx, bbox_maxy);
CREATE INDEX IF NOT EXISTS idx_dataset_classification ON Dataset(classification);
CREATE INDEX IF NOT EXISTS idx_dataset_status ON Dataset(status);

COMMENT ON TABLE Dataset IS 'Catalog of ingestable geospatial datasets derived from Page/FileReference';
