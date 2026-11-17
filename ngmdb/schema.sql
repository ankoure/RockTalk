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
    -- Set by resolve_links.py on destination pages: the URL after
    -- unwrapping NGMDB wrappers and following DOIs/handles (url keeps
    -- the original link target), and the outcome of resolving it.
    resolved_url VARCHAR(2048),
    -- Hops from url to resolved_url: [{"step": "unwrap"|"doi"|"handle"|"redirect", "url": …, "status"?: …, "error"?: …}]
    resolve_chain JSONB,
    -- 'resolved', or why the page gave no files (triage statuses, see
    -- migrations/010_triage_status.sql and ngmdb/triage.py)
    resolve_status VARCHAR(32)
        CHECK (resolve_status IN (
            'resolved',
            'needs_catalog_match','login_required','blocked','dead_link','paywalled',
            'webmap_only','raster_only','no_link','out_of_scope','relocated',
            'unreachable','no_files')),
    resolve_error TEXT,
    resolve_http_status INT,
    resolve_evidence_url VARCHAR(2048),
    resolved_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_page_url ON Page(url);
CREATE INDEX idx_page_crawl_run_id ON Page(crawl_run_id);
CREATE INDEX idx_page_resolve_status ON Page(resolve_status);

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
        CHECK (status IN ('pending','downloading','downloaded','failed','skipped','deferred_arcgis','deferred_large')),
    storage_key VARCHAR(1024),
    resolver VARCHAR(64),
    last_error TEXT,
    -- Classified reason a download failed (dead_link, blocked, ...).
    failure_status VARCHAR(32),
    attempts INT NOT NULL DEFAULT 0,
    catalog_key VARCHAR(255)
);

CREATE INDEX idx_filereference_source ON FileReference(source_page_id);
CREATE UNIQUE INDEX idx_filereference_url ON FileReference(url);
CREATE INDEX idx_filereference_status ON FileReference(status);

-- One file can be resolved from several landing pages (FileReference.url is
-- unique), so page -> file is many-to-many. source_page_id above is the first.
CREATE TABLE page_filereference (
    page_id           UUID NOT NULL REFERENCES Page(id) ON DELETE CASCADE,
    filereference_id  UUID NOT NULL REFERENCES FileReference(id) ON DELETE CASCADE,
    created_at        TIMESTAMP DEFAULT NOW(),
    PRIMARY KEY (page_id, filereference_id)
);
CREATE INDEX idx_page_filereference_fr ON page_filereference(filereference_id);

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
    schema_family VARCHAR(32),           -- detected by ingest (gems, ncgmp09, ...)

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
-- catalog_match Table
-- Per-record match of a seed page to one entry of a shared catalog page
-- (see migrations/004_catalog_match.sql).
-- ==========================
CREATE TABLE catalog_match (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    seed_page_id UUID NOT NULL REFERENCES Page(id) ON DELETE CASCADE,
    destination_page_id UUID NOT NULL REFERENCES Page(id) ON DELETE CASCADE,
    resolver VARCHAR(64) NOT NULL,
    catalog_key VARCHAR(255),
    status VARCHAR(32) NOT NULL CHECK (status IN ('matched', 'unmatched')),
    method VARCHAR(64),
    reason TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
    CHECK ((status = 'matched') = (catalog_key IS NOT NULL))
);

CREATE UNIQUE INDEX idx_catalog_match_seed_dest
    ON catalog_match(seed_page_id, destination_page_id);
CREATE INDEX idx_catalog_match_dest_key
    ON catalog_match(destination_page_id, catalog_key);

-- ==========================
-- dataset_file View
-- Dataset.source_page_id is the seed (fact) page; FileReference rows hang off
-- the *destination* pages the seed links to. Siblings (PDF + GIS zip of one
-- publication) share a dataset_id here, not a FileReference source_page_id.
-- Files from a shared catalog page (catalog_key set) only reach datasets
-- whose seed was matched to that catalog entry. They are joined on
-- (resolver, catalog_key), not on the destination page, because one
-- catalog can be linked under several URLs and each file row is stored
-- under only one of them (see migrations/005_dataset_file_catalog_key.sql).
-- ==========================
CREATE INDEX idx_filereference_resolver_catalog_key
    ON FileReference(resolver, catalog_key)
    WHERE catalog_key IS NOT NULL;

CREATE VIEW dataset_file AS
SELECT d.id          AS dataset_id,
       pf.filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM Dataset d
  JOIN Link l           ON l.source_page_id = d.source_page_id
  JOIN page_filereference pf ON pf.page_id = l.destination_page_id
  JOIN FileReference fr ON fr.id = pf.filereference_id
 WHERE fr.catalog_key IS NULL
UNION ALL
SELECT d.id          AS dataset_id,
       fr.id         AS filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM Dataset d
  JOIN Link l           ON l.source_page_id = d.source_page_id
  JOIN catalog_match cm ON cm.seed_page_id = d.source_page_id
                       AND cm.destination_page_id = l.destination_page_id
                       AND cm.status = 'matched'
  JOIN FileReference fr ON fr.resolver = cm.resolver
                       AND fr.catalog_key = cm.catalog_key;

-- ==========================
-- map_unit Table
-- One row per map unit per description source (GeMS DMU, lookup tables,
-- later PDF/LLM extraction). DMU heading rows keep a NULL unit code.
-- ==========================
CREATE TABLE map_unit (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,

    unit_code_raw VARCHAR(255),          -- exactly as found ('Qal?', 'Jgs', 'b''')
    unit_code_norm VARCHAR(255),         -- join key with features (#7 normaliser)
    name TEXT,
    full_name TEXT,
    age_text TEXT,
    description TEXT,                    -- full text, never truncated
    hierarchy_key VARCHAR(255),
    paragraph_style VARCHAR(255),        -- GeMS ParagraphStyle: unit vs heading
    geomaterial TEXT,
    geomaterial_confidence VARCHAR(64),

    description_source VARCHAR(32) NOT NULL
        CHECK (description_source IN (
            'attribute', 'gems_dmu', 'lookup_table', 'fgdc_metadata',
            'pdf_text', 'pdf_ocr', 'llm_extracted', 'manual')),
    source_filereference_id UUID REFERENCES FileReference(id) ON DELETE SET NULL,
    source_locator JSONB,                -- {"table": "DescriptionOfMapUnits", ...}
    extraction_confidence REAL CHECK (extraction_confidence BETWEEN 0 AND 1),
    schema_family VARCHAR(32),
    unit_kind VARCHAR(32) NOT NULL DEFAULT 'geologic'
        CHECK (unit_kind IN ('geologic', 'hydrostratigraphic')),

    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),

    -- Harmonised lithology and age (issue #12, migrations/011_harmonize_map_unit.sql),
    -- filled by harmonize_units.py; 'manual' rows are never overwritten.
    geomaterial_std TEXT,                -- GeMS GeoMaterialDict term
    geomaterial_std_hkey VARCHAR(32),
    geomaterial_method VARCHAR(16)
        CHECK (geomaterial_method IN ('source', 'rule', 'llm', 'manual')),
    geomaterial_score REAL CHECK (geomaterial_score BETWEEN 0 AND 1),
    geomaterial_evidence TEXT,
    age_max_ma DOUBLE PRECISION,         -- oldest bound, Ma (ICS chart)
    age_min_ma DOUBLE PRECISION,         -- youngest bound, Ma
    age_max_name VARCHAR(64),
    age_min_name VARCHAR(64),
    age_method VARCHAR(16)
        CHECK (age_method IN ('source', 'rule', 'llm', 'manual')),
    age_score REAL CHECK (age_score BETWEEN 0 AND 1),
    age_evidence TEXT,
    harmonized_at TIMESTAMP,
    CONSTRAINT map_unit_age_order_check
        CHECK (age_min_ma IS NULL OR age_max_ma IS NULL OR age_min_ma <= age_max_ma)
);

CREATE UNIQUE INDEX idx_map_unit_dataset_code_source
    ON map_unit(dataset_id, unit_code_norm, description_source);
CREATE INDEX idx_map_unit_dataset ON map_unit(dataset_id);
CREATE INDEX idx_map_unit_geomaterial_std ON map_unit(geomaterial_std);
CREATE INDEX idx_map_unit_age ON map_unit(age_max_ma, age_min_ma);

-- One description per (dataset, unit), by source priority. Headings excluded.
CREATE VIEW map_unit_best AS
SELECT DISTINCT ON (dataset_id, unit_code_norm) *
  FROM map_unit
 WHERE unit_code_norm IS NOT NULL
 ORDER BY dataset_id, unit_code_norm,
          CASE description_source
              WHEN 'gems_dmu'      THEN 0
              WHEN 'lookup_table'  THEN 1
              WHEN 'attribute'     THEN 2
              WHEN 'fgdc_metadata' THEN 3
              WHEN 'pdf_text'      THEN 4
              WHEN 'llm_extracted' THEN 5
              WHEN 'pdf_ocr'       THEN 6
              ELSE 7
          END;

-- ==========================
-- record_status Table / record_triage View
-- One triage status per NGMDB record (issue #9): rolled up from
-- page.resolve_status, filereference.failure_status and catalog_match by
-- triage_status.py, or entered by hand (triage_manual.csv).
-- ==========================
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

-- Files reachable by a record: through its links' destination pages
-- (page_filereference), or through catalog_match for shared catalog pages
-- (the same two branches as dataset_file).
CREATE VIEW record_triage AS
WITH seed AS (
    SELECT i.ngmdb_id, s.id AS seed_page_id
      FROM ngmdb_item i
      LEFT JOIN page s
        ON s.is_seed
       AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
), record_file AS (
    SELECT seed.ngmdb_id, fr.id, fr.status
      FROM seed
      JOIN link l                ON l.source_page_id = seed.seed_page_id
      JOIN page_filereference pf ON pf.page_id = l.destination_page_id
      JOIN filereference fr      ON fr.id = pf.filereference_id
     WHERE fr.catalog_key IS NULL
    UNION
    SELECT seed.ngmdb_id, fr.id, fr.status
      FROM seed
      JOIN catalog_match cm ON cm.seed_page_id = seed.seed_page_id AND cm.status = 'matched'
      JOIN filereference fr ON fr.resolver = cm.resolver AND fr.catalog_key = cm.catalog_key
), counts AS (
    SELECT seed.ngmdb_id,
           (SELECT count(*) FROM link l WHERE l.source_page_id = seed.seed_page_id) AS n_links,
           count(DISTINCT rf.id) AS n_files,
           count(DISTINCT rf.id) FILTER (WHERE rf.status = 'downloaded') AS n_downloaded,
           count(DISTINCT rf.id) FILTER (WHERE rf.status IN ('pending','downloading')) AS n_pending
      FROM seed
      LEFT JOIN record_file rf USING (ngmdb_id)
     GROUP BY seed.ngmdb_id, seed.seed_page_id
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
COMMENT ON TABLE catalog_match IS 'Per-record match of a seed page to one entry of a shared catalog page';
COMMENT ON VIEW dataset_file IS 'Dataset -> FileReference via seed page -> Link -> destination page -> page_filereference (or catalog_match for shared catalog pages)';
COMMENT ON TABLE map_unit IS 'Map unit descriptions per dataset, one row per (unit, description source)';
COMMENT ON VIEW map_unit_best IS 'Best map_unit row per (dataset, unit) by description_source priority';
COMMENT ON TABLE record_status IS 'Per-record triage status: auto roll-up or manual (issue #9)';
COMMENT ON VIEW record_triage IS 'Every ngmdb_item with file counts and triage status';
