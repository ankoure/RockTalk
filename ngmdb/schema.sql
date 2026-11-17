-- ==========================
-- Scrapy Crawl Schema for PostgreSQL
-- ==========================

-- Enable UUID extension
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ==========================
-- CrawlRun Table
-- Logs each crawl session
-- ==========================
CREATE TABLE CrawlRun (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    start_time TIMESTAMP DEFAULT NOW(),
    end_time TIMESTAMP NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    seed_metadata JSONB,
    created_at TIMESTAMP DEFAULT NOW()
);

-- ==========================
-- ngmdb_item Table
-- Seed list for the USGS spider: one row per NGMDB catalog entry.
-- Filled by seed_ngmdb_items.py from the NGMDB catalog search API;
-- the spider crawls proddesc_<ngmdb_id>.htm for every row.
-- ==========================
CREATE TABLE ngmdb_item (
    ngmdb_id INTEGER PRIMARY KEY,
    title TEXT,
    authors TEXT,
    publisher VARCHAR(512),
    series VARCHAR(512),
    publication_year INTEGER,
    map_scale VARCHAR(64),
    parent_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
);

-- ==========================
-- Page Table
-- Stores crawled page data
-- ==========================
CREATE TABLE Page (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    url VARCHAR(2048) UNIQUE NOT NULL,
    title VARCHAR(512),
    content TEXT,
    crawl_run_id UUID REFERENCES CrawlRun(id) ON DELETE CASCADE,
    is_seed BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_page_url ON Page(url);
CREATE INDEX idx_page_crawl_run_id ON Page(crawl_run_id);

-- ==========================
-- Link Table
-- Represents graph edges
-- ==========================
CREATE TABLE Link (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    source_page_id UUID REFERENCES Page(id) ON DELETE CASCADE,
    destination_page_id UUID REFERENCES Page(id) ON DELETE CASCADE,
    anchor_text VARCHAR(512),
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_link_source ON Link(source_page_id);
CREATE INDEX idx_link_destination ON Link(destination_page_id);
CREATE UNIQUE INDEX idx_link_source_destination ON Link(source_page_id, destination_page_id);

-- ==========================
-- Metadata Table
-- Key-value store for pages
-- ==========================
CREATE TABLE Metadata (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    page_id UUID REFERENCES Page(id) ON DELETE CASCADE,
    key VARCHAR(255) NOT NULL,
    value TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_metadata_page_id ON Metadata(page_id);
CREATE UNIQUE INDEX idx_metadata_key_page_id ON Metadata(page_id, key);

-- ==========================
-- FileReference Table
-- Tracks links that point to external files
-- ==========================
CREATE TABLE FileReference (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    url VARCHAR(2048) NOT NULL,
    source_page_id UUID REFERENCES Page(id) ON DELETE CASCADE,
    file_type VARCHAR(255),
    file_size BIGINT,
    checksum VARCHAR(128),
    downloaded_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT NOW(),
    status VARCHAR(32) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','downloading','downloaded','failed','skipped','deferred_arcgis')),
    storage_key VARCHAR(1024),
    resolver VARCHAR(64),
    last_error TEXT,
    attempts INT NOT NULL DEFAULT 0,
    -- classified reason for the last download failure (see page_status)
    failure_status VARCHAR(32)
);

CREATE INDEX idx_filereference_source ON FileReference(source_page_id);
CREATE UNIQUE INDEX idx_filereference_url ON FileReference(url);
CREATE INDEX idx_filereference_status ON FileReference(status);

-- ==========================
-- Dataset Table
-- Catalog of ingestable geospatial datasets (one row per Page at backfill,
-- optionally split per-layer by the ingester).
-- ==========================
CREATE TABLE Dataset (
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

CREATE UNIQUE INDEX idx_dataset_source_page_backfill
    ON Dataset(source_page_id) WHERE source_layer IS NULL;
CREATE INDEX idx_dataset_bbox
    ON Dataset(bbox_minx, bbox_miny, bbox_maxx, bbox_maxy);
CREATE INDEX idx_dataset_classification ON Dataset(classification);
CREATE INDEX idx_dataset_status ON Dataset(status);

-- ==========================
-- Foreign Key Constraints
-- ==========================
ALTER TABLE Link
    ADD CONSTRAINT fk_link_source FOREIGN KEY (source_page_id) REFERENCES Page(id) ON DELETE CASCADE,
    ADD CONSTRAINT fk_link_destination FOREIGN KEY (destination_page_id) REFERENCES Page(id) ON DELETE CASCADE;

ALTER TABLE Metadata
    ADD CONSTRAINT fk_metadata_page FOREIGN KEY (page_id) REFERENCES Page(id) ON DELETE CASCADE;

ALTER TABLE FileReference
    ADD CONSTRAINT fk_filereference_page FOREIGN KEY (source_page_id) REFERENCES Page(id) ON DELETE CASCADE;

-- ==========================
-- dataset_file View
-- Dataset.source_page_id is the seed (fact) page; FileReference rows hang off
-- the *destination* pages the seed links to. Siblings (PDF + GIS zip of one
-- publication) share a dataset_id here, not a FileReference source_page_id.
-- ==========================
CREATE VIEW dataset_file AS
SELECT d.id          AS dataset_id,
       fr.id         AS filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM Dataset d
  JOIN Link l           ON l.source_page_id = d.source_page_id
  JOIN FileReference fr ON fr.source_page_id = l.destination_page_id;

-- ==========================
-- Triage status (issue #9, migration 004)
-- page_status: why a destination page produced no files (resolve_links.py)
-- record_status: per-record roll-up or manual status (triage_status.py)
-- catalog_entry / catalog_match: shared catalog pages matched to records
-- record_triage: acceptance view; triage_state = 'untriaged' should be empty
-- ==========================
-- Shared by page_status, record_status and filereference.failure_status.
--   needs_catalog_match  shared/generic page; files must come from a catalog matcher
--   login_required       login wall (HTTP 401 or a login form)
--   blocked              WAF/bot challenge, HTTP 403, or robots.txt disallows us
--   dead_link            HTTP 404/410, DNS failure, or a deleted ArcGIS item
--   paywalled            store page or price list; no free download
--   webmap_only          only an interactive web map/app, no downloadable data
--   raster_only          only scanned images were downloaded
--   no_link              the fact page has no outbound links
--   out_of_scope         not a map product (manual)
--   relocated            files found at a new location (manual or relocator)
--   unreachable          TLS failure, timeout, 5xx, unsupported scheme; may be transient
--   no_files             page loads but links no downloadable files

CREATE TABLE page_status (
    page_id UUID PRIMARY KEY REFERENCES Page(id) ON DELETE CASCADE,
    status VARCHAR(32) NOT NULL CHECK (status IN (
        'needs_catalog_match','login_required','blocked','dead_link','paywalled',
        'webmap_only','raster_only','no_link','out_of_scope','relocated',
        'unreachable','no_files')),
    reason TEXT NOT NULL,
    http_status INT,
    evidence_url VARCHAR(2048),
    checked_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_page_status_status ON page_status(status);

CREATE TABLE record_status (
    ngmdb_id INTEGER PRIMARY KEY REFERENCES ngmdb_item(ngmdb_id) ON DELETE CASCADE,
    status VARCHAR(32) NOT NULL CHECK (status IN (
        'needs_catalog_match','login_required','blocked','dead_link','paywalled',
        'webmap_only','raster_only','no_link','out_of_scope','relocated',
        'unreachable','no_files')),
    reason TEXT NOT NULL,
    evidence_url VARCHAR(2048),
    source VARCHAR(16) NOT NULL DEFAULT 'auto' CHECK (source IN ('auto','manual')),
    checked_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_record_status_status ON record_status(status);

CREATE TABLE catalog_entry (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    extractor VARCHAR(64) NOT NULL,
    entry_key VARCHAR(512) NOT NULL,
    catalog_url VARCHAR(2048) NOT NULL,
    series_number VARCHAR(128),
    place_names TEXT[],
    scale VARCHAR(16),
    title TEXT,
    files JSONB NOT NULL DEFAULT '[]'::jsonb,
    fetched_at TIMESTAMP NOT NULL DEFAULT NOW(),
    UNIQUE (extractor, entry_key)
);

-- One row per (record, extractor). catalog_entry_id is NULL when the record
-- could not be matched (method 'unmatched' or 'ambiguous'); those rows are
-- the manual-review list.
CREATE TABLE catalog_match (
    ngmdb_id INTEGER NOT NULL REFERENCES ngmdb_item(ngmdb_id) ON DELETE CASCADE,
    extractor VARCHAR(64) NOT NULL,
    catalog_entry_id UUID REFERENCES catalog_entry(id) ON DELETE CASCADE,
    method VARCHAR(16) NOT NULL
        CHECK (method IN ('series','place','title','unmatched','ambiguous')),
    score DOUBLE PRECISION,
    note TEXT,
    matched_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (ngmdb_id, extractor)
);

CREATE VIEW record_triage AS
WITH seed AS (
    SELECT i.ngmdb_id, s.id AS seed_page_id
      FROM ngmdb_item i
      LEFT JOIN page s
        ON s.is_seed
       AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
), counts AS (
    SELECT seed.ngmdb_id,
           count(DISTINCT l.id)  AS n_links,
           count(DISTINCT fr.id) AS n_files,
           count(DISTINCT fr.id) FILTER (WHERE fr.status = 'downloaded') AS n_downloaded,
           count(DISTINCT fr.id) FILTER (WHERE fr.status IN ('pending','downloading')) AS n_pending
      FROM seed
      LEFT JOIN link l           ON l.source_page_id = seed.seed_page_id
      LEFT JOIN filereference fr ON fr.source_page_id = l.destination_page_id
     GROUP BY seed.ngmdb_id
)
SELECT i.ngmdb_id,
       i.publisher,
       i.title,
       c.n_links,
       c.n_files,
       c.n_downloaded,
       c.n_pending,
       CASE
           WHEN rs.status IS NOT NULL THEN rs.status
           WHEN c.n_downloaded > 0    THEN 'downloaded'
           WHEN c.n_pending > 0       THEN 'in_progress'
           ELSE 'untriaged'
       END AS triage_state,
       rs.status,
       rs.reason,
       rs.evidence_url,
       rs.source AS status_source,
       rs.checked_at
  FROM ngmdb_item i
  JOIN counts c USING (ngmdb_id)
  LEFT JOIN record_status rs USING (ngmdb_id);

-- ==========================
-- Completed Schema
-- ==========================
COMMENT ON TABLE CrawlRun IS 'Logs each individual crawl session';
COMMENT ON TABLE ngmdb_item IS 'NGMDB catalog entries the USGS spider seeds from';
COMMENT ON TABLE Page IS 'Stores crawled page data';
COMMENT ON TABLE Link IS 'Represents relationships between pages as graph edges';
COMMENT ON TABLE Metadata IS 'Stores key-value metadata for each page';
COMMENT ON TABLE FileReference IS 'Tracks links pointing to external files';
COMMENT ON TABLE Dataset IS 'Catalog of ingestable geospatial datasets derived from Page/FileReference';
COMMENT ON VIEW dataset_file IS 'Dataset -> FileReference via seed page -> Link -> destination page';
COMMENT ON TABLE page_status IS 'Why a destination page produced no FileReference rows (issue #9)';
COMMENT ON TABLE record_status IS 'Per-record triage status: auto roll-up or manual (issue #9)';
COMMENT ON TABLE catalog_entry IS 'Entries parsed from shared catalog pages by catalog_match extractors';
COMMENT ON TABLE catalog_match IS 'Record -> catalog entry matches (NULL entry = manual review)';
COMMENT ON VIEW record_triage IS 'Every ngmdb_item with file counts and triage status';
