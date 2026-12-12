-- ==========================
-- Scrapy Crawl Schema for PostgreSQL
-- ==========================

-- Enable UUID extension
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
-- Trigram index on map_unit.name for fuzzy formation-name search (#11)
CREATE EXTENSION IF NOT EXISTS pg_trgm;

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
    -- NGMDB's geologic themes for the entry: any of bedrock, engineering,
    -- other, structure, surficial (migrations/035_ngmdb_item_themes.sql).
    -- Empty when not known.
    themes TEXT[] NOT NULL DEFAULT '{}',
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
    -- migrations/010_triage_status.sql and rocktalk/triage.py)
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
-- Catalog of ingestable geospatial datasets: one row per seed Page at
-- backfill (source_layer NULL). The ingester splits a multi-map container
-- (#157, migrations/020_dataset_split.sql) into one row per map: same
-- source_page_id, source_layer '<map_scope>=<map id>' ('product_id={...}'),
-- while the container's own row gets status 'split' and no features.
-- A package with both a surficial and a bedrock map of one area keeps the
-- seed row for the layer the ingester selects, and the other map gets a row
-- with source_layer 'theme=bedrock' (or 'theme=surficial'); both are
-- 'ingested' and classified by their layer's theme.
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
        CHECK (status IN ('pending','ingested','failed','skipped','split')),
    last_error TEXT,
    attempts INT NOT NULL DEFAULT 0,

    ingested_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX idx_dataset_source_page_backfill
    ON Dataset(source_page_id) WHERE source_layer IS NULL;
CREATE UNIQUE INDEX idx_dataset_source_page_layer
    ON Dataset(source_page_id, source_layer) WHERE source_layer IS NOT NULL;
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
    unit_code_fold VARCHAR(255),         -- lower(unit_code_norm); fallback match only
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
            'pdf_text', 'doc_text', 'pdf_ocr', 'llm_extracted', 'manual')),
    source_filereference_id UUID REFERENCES FileReference(id) ON DELETE SET NULL,
    source_locator JSONB,                -- {"table": "DescriptionOfMapUnits", ...}
    extraction_confidence REAL CHECK (extraction_confidence BETWEEN 0 AND 1),
    schema_family VARCHAR(32),
    unit_kind VARCHAR(32) NOT NULL DEFAULT 'geologic'
        CHECK (unit_kind IN ('geologic', 'hydrostratigraphic')),

    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),

    -- Full-text search (#11): code/name/full_name (A), age/geomaterial (B),
    -- description (C).
    description_tsv tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english'::regconfig,
            coalesce(unit_code_raw, '') || ' ' || coalesce(name, '') || ' ' ||
            coalesce(full_name, '')), 'A') ||
        setweight(to_tsvector('english'::regconfig,
            coalesce(age_text, '') || ' ' || coalesce(geomaterial, '')), 'B') ||
        setweight(to_tsvector('english'::regconfig,
            coalesce(description, '')), 'C')
    ) STORED,
    -- Harmonised lithology and age (issue #12, migrations/014_harmonize_map_unit.sql),
    -- filled by harmonize_units.py, and by nlp/extract.py where the rules
    -- scored under the review cut ('model'); 'manual' rows are never overwritten.
    geomaterial_std TEXT,                -- GeMS GeoMaterialDict term
    geomaterial_std_hkey VARCHAR(32),
    -- 'model': nlp/extract.py, from a model run's record (migration 033, #236)
    geomaterial_method VARCHAR(16)
        CHECK (geomaterial_method IN ('source', 'rule', 'llm', 'model', 'manual')),
    geomaterial_score REAL CHECK (geomaterial_score BETWEEN 0 AND 1),
    geomaterial_evidence TEXT,
    age_max_ma DOUBLE PRECISION,         -- oldest bound, Ma (ICS chart)
    age_min_ma DOUBLE PRECISION,         -- youngest bound, Ma
    age_max_name VARCHAR(64),
    age_min_name VARCHAR(64),
    age_method VARCHAR(16)
        CHECK (age_method IN ('source', 'rule', 'llm', 'model', 'manual')),
    age_score REAL CHECK (age_score BETWEEN 0 AND 1),
    age_evidence TEXT,
    harmonized_at TIMESTAMP,
    geomaterial_llm_at TIMESTAMP,         -- last LLM answer (migration 015)
    -- map_unit_best's first sort key, stored for idx_map_unit_best so that
    -- GET /units's "is there a better row" check reads only the index
    -- (migration 031, #201).
    no_description BOOLEAN
        GENERATED ALWAYS AS (coalesce(octet_length(description), 0) = 0) STORED,
    CONSTRAINT map_unit_age_order_check
        CHECK (age_min_ma IS NULL OR age_max_ma IS NULL OR age_min_ma <= age_max_ma)
);

CREATE INDEX idx_map_unit_description_tsv ON map_unit USING GIN (description_tsv);
CREATE INDEX idx_map_unit_name_trgm ON map_unit USING GIN (name gin_trgm_ops);

CREATE UNIQUE INDEX idx_map_unit_dataset_code_source
    ON map_unit(dataset_id, unit_code_norm, description_source);
CREATE INDEX idx_map_unit_dataset ON map_unit(dataset_id);
CREATE INDEX idx_map_unit_geomaterial_std ON map_unit(geomaterial_std);
CREATE INDEX idx_map_unit_age ON map_unit(age_max_ma, age_min_ma);
CREATE INDEX idx_map_unit_dataset_fold ON map_unit(dataset_id, unit_code_fold);
CREATE INDEX idx_map_unit_best
    ON map_unit (dataset_id, unit_code_norm, no_description, description_source);

-- Ranking a search reads every match's tsvector: keep it in the row, not in
-- TOAST, where each was a page read of its own (migration 031, #201).
ALTER TABLE map_unit ALTER COLUMN description_tsv SET STORAGE MAIN;

-- Description-source priority; lower is more trusted. Shared by
-- map_unit_best and the GET /units search (#11).
CREATE FUNCTION map_unit_source_rank(src TEXT) RETURNS INT
LANGUAGE SQL IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE src
        WHEN 'gems_dmu'      THEN 0
        WHEN 'lookup_table'  THEN 1
        WHEN 'attribute'     THEN 2
        WHEN 'fgdc_metadata' THEN 3
        WHEN 'pdf_text'      THEN 4
        WHEN 'doc_text'      THEN 4
        WHEN 'llm_extracted' THEN 5
        WHEN 'pdf_ocr'       THEN 6
        ELSE 7
    END
$$;

-- One description per (dataset, unit): a described row first, then by
-- source priority (migration 018). Headings excluded.
CREATE VIEW map_unit_best AS
SELECT DISTINCT ON (dataset_id, unit_code_norm) *
  FROM map_unit
 WHERE unit_code_norm IS NOT NULL
 ORDER BY dataset_id, unit_code_norm,
          coalesce(octet_length(description), 0) = 0,
          map_unit_source_rank(description_source);

-- ==========================
-- feature_unit_codes Table / unit_join_coverage View
-- Distinct normalised unit codes per dataset parquet and their join
-- coverage against map_unit_best (issue #7; see migration 012). A described
-- match beats an undescribed one, then method order (migration 021).
-- ==========================
CREATE TABLE feature_unit_codes (
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_raw VARCHAR(255) NOT NULL,   -- as found in the unit column
    unit_code_norm VARCHAR(255) NOT NULL,  -- unit_codes.normalize_unit_code
    unit_code_fold VARCHAR(255) NOT NULL,
    queried BOOLEAN NOT NULL DEFAULT FALSE,
    components TEXT[] NOT NULL DEFAULT '{}',  -- parts of a composite label
    unit_column VARCHAR(128),
    n_features INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, unit_code_raw)
);
CREATE INDEX idx_feature_unit_codes_norm
    ON feature_unit_codes(dataset_id, unit_code_norm);

-- Borrowed descriptions (#224): a code with no description of its own
-- borrows the same unit's from a neighboring sheet, on group (#220) or
-- seam (#223) evidence. Written by borrow_descriptions.py; migration 030.
CREATE TABLE unit_description_borrow (
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm VARCHAR(255) NOT NULL,      -- feature_unit_codes.unit_code_norm
    map_unit_id UUID NOT NULL                  -- the row whose text is served
        REFERENCES map_unit(id) ON DELETE CASCADE,
    donor_dataset_id UUID NOT NULL             -- the occurrence that links them:
        REFERENCES Dataset(id) ON DELETE CASCADE,  -- the group member or the seam
    donor_unit_code_norm VARCHAR(255) NOT NULL,     -- neighbor
    evidence VARCHAR(16) NOT NULL CHECK (evidence IN ('group', 'seam')),
    score REAL,                                -- seam: the smaller of the two shares
    group_id INTEGER,                          -- unit_group.id (#220) at run time; no
                                               -- FK, since a rerun rebuilds groups
    method_version SMALLINT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, unit_code_norm),
    CHECK (donor_dataset_id <> dataset_id)
);
CREATE INDEX idx_unit_description_borrow_map_unit
    ON unit_description_borrow(map_unit_id);
CREATE INDEX idx_unit_description_borrow_donor
    ON unit_description_borrow(donor_dataset_id);

CREATE TABLE unit_description_borrow_verdict (
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm VARCHAR(255) NOT NULL,
    lender_dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    lender_unit_code_norm VARCHAR(255) NOT NULL,
    verdict VARCHAR(8) NOT NULL CHECK (verdict IN ('right', 'wrong')),
    note TEXT,
    reviewed_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, unit_code_norm, lender_dataset_id, lender_unit_code_norm)
);

CREATE VIEW feature_unit_match AS
SELECT f.dataset_id,
       f.unit_code_raw,
       f.unit_code_norm,
       f.queried,
       f.n_features,
       m.map_unit_id,
       m.match_method,
       m.matched_code,
       coalesce(m.described, FALSE) AS has_description,
       b.map_unit_id AS borrowed_map_unit_id,
       b.evidence AS borrowed_via
  FROM feature_unit_codes f
  LEFT JOIN LATERAL (
      SELECT mu.id AS map_unit_id, mu.unit_code_norm AS matched_code,
             k.method AS match_method,
             (length(btrim(coalesce(mu.description, ''))) > 0
              AND coalesce(mu.paragraph_style, '') NOT ILIKE 'heading%') AS described
        FROM (
              SELECT 1 AS rank, 0::bigint AS part, 'exact' AS method,
                     f.unit_code_norm AS key, FALSE AS folded
              UNION ALL SELECT 2, 0, 'fold', f.unit_code_fold, TRUE
              UNION ALL SELECT 3, p.n, 'component', p.c, FALSE
                          FROM unnest(f.components) WITH ORDINALITY AS p(c, n)
              UNION ALL SELECT 4, p.n, 'component_fold', lower(p.c), TRUE
                          FROM unnest(f.components) WITH ORDINALITY AS p(c, n)
             ) k
        JOIN map_unit_best mu
          ON mu.dataset_id = f.dataset_id
         AND ((NOT k.folded AND mu.unit_code_norm = k.key)
              OR (k.folded AND mu.unit_code_fold = k.key
                  AND (SELECT count(*) FROM map_unit_best m2
                        WHERE m2.dataset_id = f.dataset_id
                          AND m2.unit_code_fold = k.key) = 1))
       ORDER BY described DESC, k.rank, k.part
       LIMIT 1
  ) m ON TRUE
  -- Last: a code with no description of its own borrows one, if the lender
  -- row still has text (#224). One primary-key lookup per undescribed code.
  LEFT JOIN LATERAL (
      SELECT bd.map_unit_id, bd.evidence
        FROM unit_description_borrow bd
        JOIN map_unit lu ON lu.id = bd.map_unit_id
       WHERE NOT coalesce(m.described, FALSE)
         AND bd.dataset_id = f.dataset_id
         AND bd.unit_code_norm = f.unit_code_norm
         AND coalesce(octet_length(lu.description), 0) > 0
         AND coalesce(lu.paragraph_style, '') NOT ILIKE 'heading%'
  ) b ON TRUE;

CREATE VIEW unit_join_coverage AS
SELECT fm.dataset_id,
       count(DISTINCT fm.unit_code_norm)                                          AS codes_in_features,
       count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.map_unit_id IS NOT NULL) AS codes_matched,
       count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.has_description)        AS codes_with_description,
       round(count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.map_unit_id IS NOT NULL)::numeric
             / nullif(count(DISTINCT fm.unit_code_norm), 0), 4)                   AS match_rate,
       round(count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.has_description)::numeric
             / nullif(count(DISTINCT fm.unit_code_norm), 0), 4)                   AS description_rate,
       sum(fm.n_features)                                                         AS features,
       coalesce(sum(fm.n_features) FILTER (WHERE fm.map_unit_id IS NOT NULL), 0)  AS features_matched,
       count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.match_method <> 'exact') AS codes_matched_fallback,
       array_agg(DISTINCT fm.unit_code_norm ORDER BY fm.unit_code_norm)
           FILTER (WHERE fm.map_unit_id IS NULL)                                  AS unmatched_codes,
       count(DISTINCT fm.unit_code_norm)
           FILTER (WHERE NOT fm.has_description
                     AND fm.borrowed_map_unit_id IS NOT NULL)                     AS codes_described_via_group,
       round(count(DISTINCT fm.unit_code_norm)
                 FILTER (WHERE fm.has_description
                            OR fm.borrowed_map_unit_id IS NOT NULL)::numeric
             / nullif(count(DISTINCT fm.unit_code_norm), 0), 4)                   AS description_rate_with_groups
  FROM feature_unit_match fm
 GROUP BY fm.dataset_id;

-- ==========================
-- archive_member Table
-- Member manifest of each downloaded archive (#5): 'local' from the ingester,
-- 'remote' from zip central-directory Range reads of deferred_large files.
-- ==========================
CREATE TABLE archive_member (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    filereference_id UUID NOT NULL REFERENCES FileReference(id) ON DELETE CASCADE,
    path VARCHAR(2048) NOT NULL,
    size BIGINT,
    compressed_size BIGINT,
    kind VARCHAR(32) NOT NULL,           -- sidecars.sniff_kind()
    source VARCHAR(16) NOT NULL DEFAULT 'local' CHECK (source IN ('local','remote')),
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX idx_archive_member_ref_path ON archive_member(filereference_id, path);
CREATE INDEX idx_archive_member_kind ON archive_member(kind);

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
-- Users who log in through the identity provider (migration 022, #188). The
-- API checks their login token and makes the row on their first request,
-- keyed by the token's issuer and subject. deploy/api_role.sql lets the
-- read-only API role insert here, and nowhere else.
-- ==========================
CREATE TABLE app_user (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    idp_issuer TEXT NOT NULL,           -- the token's iss: which user pool
    idp_subject TEXT NOT NULL,          -- the token's sub: the provider's id for the user
    email TEXT,                         -- from the provider, when the row is made
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    UNIQUE (idp_issuer, idp_subject)
);

-- ==========================
-- API keys for the bbox report API (migration 016). Clients send a key in
-- the X-API-Key header; only its SHA-256 hash is stored. rocktalk/ops/api_keys.py
-- creates, lists and revokes keys.
-- ==========================
CREATE TABLE api_key (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name TEXT NOT NULL,                 -- who or what the key is for
    key_prefix VARCHAR(16) NOT NULL,    -- first characters, for listings
    key_hash CHAR(64) NOT NULL UNIQUE,  -- SHA-256 of the whole key, hex
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMP,
    -- The user who owns the key (migration 022); NULL for admin-made keys
    user_id UUID REFERENCES app_user (id) ON DELETE CASCADE
);
CREATE INDEX api_key_user_id_idx ON api_key (user_id);

-- ==========================
-- data_release Table (migration 023, #192)
-- Published snapshots the API serves: a release_<id> schema with copies of
-- the tables it reads, parquets under keys nothing overwrites, and a tile
-- archive (rocktalk/publish/publish_release.py). The API reads the current one.
-- Rows are never deleted: pruning marks them 'pruned'.
-- ==========================
CREATE TABLE data_release (
    id VARCHAR(32) PRIMARY KEY,             -- UTC build start, YYYYMMDD-HHMMSS
    schema_name VARCHAR(63) NOT NULL UNIQUE,
    status VARCHAR(16) NOT NULL DEFAULT 'building'
        CHECK (status IN ('building', 'ready', 'failed', 'pruned')),
    is_current BOOLEAN NOT NULL DEFAULT FALSE,
    tiles_key VARCHAR(1024),
    snapshot_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ready_at TIMESTAMPTZ,
    current_since TIMESTAMPTZ,
    retired_at TIMESTAMPTZ,
    git_commit VARCHAR(40),
    stats JSONB,
    notes TEXT,
    CHECK (NOT is_current OR status = 'ready')
);
CREATE UNIQUE INDEX idx_data_release_current ON data_release(is_current) WHERE is_current;
-- metadata_terms / publisher_terms / dataset_terms Tables
-- Each source's use constraints and attribution terms (#182, migration 025):
-- what each metadata file says, what each publisher's website says
-- (rocktalk/publish/publisher_terms.csv), and one class per dataset RockTalk serves
-- (ingested, or with map units), the stricter of the two. Filled by
-- source_terms.py.
-- ==========================
CREATE TABLE metadata_terms (
    filereference_id UUID NOT NULL REFERENCES FileReference(id) ON DELETE CASCADE,
    member_path VARCHAR(2048) NOT NULL,      -- archive_member.path of the metadata file
    standard VARCHAR(16)
        CHECK (standard IN ('fgdc', 'iso19115', 'arcgis')),  -- NULL: states no terms
    use_constraints TEXT,
    access_constraints TEXT,
    distribution_liability TEXT,
    data_credit TEXT,
    read_error TEXT,                         -- set when the file wasn't read
    read_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (filereference_id, member_path)
);

CREATE TABLE publisher_terms (
    publisher VARCHAR(512) PRIMARY KEY,      -- dataset.publisher, exactly
    terms_class VARCHAR(16) NOT NULL
        CHECK (terms_class IN ('public_domain', 'attribution', 'restricted', 'unknown')),
    terms_url VARCHAR(2048),                 -- where the terms were read
    checked_on DATE,                         -- when
    summary TEXT NOT NULL,                   -- what they say, quoted or paraphrased
    -- For publishers with restricted datasets: ask for permission, keep the
    -- source out of paid features, drop it, or 'permitted' (its terms allow
    -- RockTalk's use, or the publisher granted it; decision_note says which).
    -- 'pending' until decided.
    decision VARCHAR(16) NOT NULL DEFAULT 'none'
        CHECK (decision IN ('none', 'pending', 'ask_permission', 'permitted',
                            'exclude_paid', 'drop')),
    decision_note TEXT,
    -- Its text in a public release of the training dataset (#233, migration
    -- 032): 'permitted' (it agreed, or its terms allow it), 'refused', or
    -- NULL (not asked, no answer). decision_note says which.
    dataset_use VARCHAR(16)
        CHECK (dataset_use IN ('permitted', 'refused')),
    loaded_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE TABLE dataset_terms (
    dataset_id UUID PRIMARY KEY REFERENCES Dataset(id) ON DELETE CASCADE,
    terms_class VARCHAR(16) NOT NULL
        CHECK (terms_class IN ('public_domain', 'attribution', 'restricted', 'unknown')),
    metadata_class VARCHAR(16)               -- NULL: no metadata file states terms
        CHECK (metadata_class IN ('public_domain', 'attribution', 'restricted')),
    publisher_class VARCHAR(16)              -- NULL: publisher not in publisher_terms
        CHECK (publisher_class IN ('public_domain', 'attribution', 'restricted', 'unknown')),
    basis VARCHAR(16) NOT NULL
        CHECK (basis IN ('metadata', 'publisher', 'both', 'none')),
    evidence TEXT,                           -- the sentence that decided terms_class
    filereference_id UUID,                   -- the metadata file it came from, if any
    member_path VARCHAR(2048),
    classified_at TIMESTAMP NOT NULL DEFAULT NOW(),
    FOREIGN KEY (filereference_id, member_path)
        REFERENCES metadata_terms(filereference_id, member_path) ON DELETE SET NULL
);

CREATE INDEX idx_dataset_terms_class ON dataset_terms(terms_class);

-- ==========================
-- Report jobs (migration 024, #185): POST /reports records one and puts it on
-- the report queue; the Lambda worker (rocktalk/api/lambda_worker.py) runs it
-- on the data release recorded here, writes the result to
-- s3://$BUCKET_NAME/reports/<id>/result.json.gz, and updates the row.
-- rocktalk_api inserts and updates rows here (deploy/api_role.sql grants it).
-- rocktalk/api/report_store.py has the queries.
-- ==========================
CREATE TABLE report (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    owner_id UUID NOT NULL,             -- user_id if set, else api_key_id
    user_id UUID REFERENCES app_user (id) ON DELETE CASCADE,
    api_key_id UUID REFERENCES api_key (id),
    kind TEXT NOT NULL,                 -- 'report'
    params JSONB NOT NULL,
    params_hash CHAR(64) NOT NULL,      -- SHA-256 of kind, params, data_release
    data_release TEXT,                  -- the release it reads; NULL: the pipeline's tables
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    attempts SMALLINT NOT NULL DEFAULT 0,
    result_key TEXT,
    result_bytes BIGINT,
    reused_from UUID REFERENCES report (id),
    error TEXT,
    files_read INTEGER,
    features_in_bbox BIGINT,
    peak_rss_bytes BIGINT,
    CHECK (owner_id = coalesce(user_id, api_key_id))
);
CREATE INDEX report_owner_created_idx ON report (owner_id, created_at DESC);
CREATE UNIQUE INDEX report_active_uniq
    ON report (owner_id, params_hash) WHERE status IN ('queued', 'running');
CREATE INDEX report_done_hash_idx
    ON report (params_hash, finished_at DESC) WHERE status = 'done';

-- ==========================
-- unit_group / unit_group_member / unit_pair_verdict Tables (migration 026, #220)
-- One publisher's occurrences (dataset_id, unit_code_norm) of the same map
-- unit across neighboring sheets, grouped without chaining by
-- rocktalk/units/group_units.py (rules in unit_grouping.py). text_variant numbers
-- a group's texts 1..n; joined_by/score/relation describe the link through
-- which a member joined (NULL for the group's anchor). Verdicts are keyed on
-- the pair of occurrences and survive reruns. Groups never change map_unit.
-- ==========================
CREATE TABLE unit_group (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    publisher VARCHAR(512) NOT NULL,         -- dataset.publisher, exactly
    kind VARCHAR(16) NOT NULL CHECK (kind IN ('same_text', 'same_unit')),
    -- The row whose text stands for the group (#221); NULL until picked.
    canonical_map_unit_id UUID REFERENCES map_unit(id) ON DELETE SET NULL,
    member_count INT NOT NULL CHECK (member_count >= 2),
    method_version VARCHAR(32) NOT NULL,     -- group_units.METHOD_VERSION
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_unit_group_publisher ON unit_group(publisher);
CREATE INDEX idx_unit_group_canonical ON unit_group(canonical_map_unit_id)
    WHERE canonical_map_unit_id IS NOT NULL;

CREATE TABLE unit_group_member (
    group_id INTEGER NOT NULL REFERENCES unit_group(id) ON DELETE CASCADE,
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm VARCHAR(255) NOT NULL,
    text_variant SMALLINT NOT NULL CHECK (text_variant >= 1),
    joined_by VARCHAR(16)
        CHECK (joined_by IN ('identical', 'near_duplicate', 'same_unit', 'manual')),
    score REAL CHECK (score BETWEEN 0 AND 1),
    relation VARCHAR(8) CHECK (relation IN ('touches', 'overlaps')),
    same_scale BOOLEAN,
    via_dataset_id UUID,
    via_unit_code_norm VARCHAR(255),
    PRIMARY KEY (dataset_id, unit_code_norm),
    CHECK ((joined_by IS NULL) = (via_dataset_id IS NULL))
);
CREATE INDEX idx_unit_group_member_group ON unit_group_member(group_id, text_variant);

CREATE TABLE unit_pair_verdict (
    -- The pair in a fixed order: (dataset_id_a, unit_code_norm_a) sorts first.
    dataset_id_a UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm_a VARCHAR(255) NOT NULL,
    dataset_id_b UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm_b VARCHAR(255) NOT NULL,
    verdict VARCHAR(16) NOT NULL
        CHECK (verdict IN ('same_text', 'same_unit', 'different_unit')),
    note TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id_a, unit_code_norm_a, dataset_id_b, unit_code_norm_b),
    CHECK ((dataset_id_a::text, unit_code_norm_a) < (dataset_id_b::text, unit_code_norm_b))
);

-- ==========================
-- unit_text_variant / unit_canonical_choice Tables, map_unit_canonical View
-- One canonical description per text variant of a unit group (#221; see
-- migrations/027_unit_canonical.sql and rocktalk/units/canonical_units.py). Needs
-- unit_group (#220, migrations/026_unit_group.sql) above.
-- ==========================
CREATE TABLE unit_text_variant (
    group_id INTEGER NOT NULL REFERENCES unit_group(id) ON DELETE CASCADE,
    text_variant SMALLINT NOT NULL CHECK (text_variant >= 1),
    -- The canonical occurrence, and its map_unit_best row when picked.
    canonical_dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    canonical_unit_code_norm VARCHAR(255) NOT NULL,
    canonical_map_unit_id UUID REFERENCES map_unit(id) ON DELETE SET NULL,
    members SMALLINT NOT NULL CHECK (members >= 1),
    -- The criterion that decided the pick (canonical.REASONS), and a short
    -- trace of every step that narrowed the candidates.
    reason VARCHAR(16) NOT NULL
        CHECK (reason IN ('manual', 'source_rank', 'text_quality', 'medoid', 'newest',
                          'tie', 'only_copy')),
    reason_detail TEXT,
    quality REAL CHECK (quality BETWEEN 0 AND 1),   -- the canonical copy's text quality
    -- The copies state different numbers (a thickness, an elevation): the
    -- canonical text may not fit every sheet.
    numbers_differ BOOLEAN NOT NULL DEFAULT FALSE,
    is_group_label BOOLEAN NOT NULL DEFAULT FALSE,
    label_reason VARCHAR(16)
        CHECK (label_reason IN ('only_variant', 'source_rank', 'members', 'text_quality',
                                'newest', 'anchor')),
    method_version VARCHAR(32) NOT NULL,     -- canonical.METHOD_VERSION
    picked_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (group_id, text_variant),
    CHECK (is_group_label = (label_reason IS NOT NULL))
);
CREATE INDEX idx_unit_text_variant_canonical ON unit_text_variant(canonical_map_unit_id)
    WHERE canonical_map_unit_id IS NOT NULL;
CREATE UNIQUE INDEX idx_unit_text_variant_label ON unit_text_variant(group_id)
    WHERE is_group_label;

CREATE TABLE unit_canonical_choice (
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm VARCHAR(255) NOT NULL,
    note TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, unit_code_norm)
);

-- Keyed reads (WHERE dataset_id = ANY(...) AND unit_code_norm = ANY(...))
-- stay on indexes: unit_group_member's primary key, then a LATERAL lookup of
-- the occurrence's best row on idx_map_unit_dataset_code_source (the same
-- order as map_unit_best, whose DISTINCT ON a join can't push keys into),
-- then primary keys.
CREATE VIEW map_unit_canonical AS
SELECT m.dataset_id,
       m.unit_code_norm,
       m.group_id,
       g.publisher,
       g.kind                                          AS group_kind,
       m.text_variant,
       own.id                                          AS map_unit_id,
       coalesce(c.id, own.id)                          AS canonical_map_unit_id,
       coalesce(c.id, own.id) = own.id                 AS is_canonical,
       v.reason                                        AS canonical_reason,
       (SELECT count(*) FROM unit_group_member x
         WHERE x.group_id = m.group_id AND x.text_variant = m.text_variant)::int
                                                       AS variant_members,
       (SELECT count(DISTINCT x.text_variant) FROM unit_group_member x
         WHERE x.group_id = m.group_id)::int           AS group_variants,
       coalesce(v.numbers_differ, FALSE)               AS numbers_differ,
       CASE WHEN c.id IS NULL THEN own.name ELSE c.name END               AS canonical_name,
       CASE WHEN c.id IS NULL THEN own.description ELSE c.description END AS canonical_description,
       g.canonical_map_unit_id                         AS group_label_map_unit_id,
       -- One set of harmonised values per text variant: the canonical row's,
       -- except where the member's own value came from its source or a
       -- reviewer, or the canonical row has none.
       CASE WHEN h.geo THEN c.geomaterial_std      ELSE own.geomaterial_std      END AS geomaterial_std,
       CASE WHEN h.geo THEN c.geomaterial_std_hkey ELSE own.geomaterial_std_hkey END AS geomaterial_std_hkey,
       CASE WHEN h.geo THEN c.geomaterial_method   ELSE own.geomaterial_method   END AS geomaterial_method,
       CASE WHEN h.geo THEN c.geomaterial_score    ELSE own.geomaterial_score    END AS geomaterial_score,
       CASE WHEN h.geo THEN 'canonical' ELSE 'own' END                               AS geomaterial_from,
       CASE WHEN h.age THEN c.age_max_ma   ELSE own.age_max_ma   END AS age_max_ma,
       CASE WHEN h.age THEN c.age_min_ma   ELSE own.age_min_ma   END AS age_min_ma,
       CASE WHEN h.age THEN c.age_max_name ELSE own.age_max_name END AS age_max_name,
       CASE WHEN h.age THEN c.age_min_name ELSE own.age_min_name END AS age_min_name,
       CASE WHEN h.age THEN c.age_method   ELSE own.age_method   END AS age_method,
       CASE WHEN h.age THEN c.age_score    ELSE own.age_score    END AS age_score,
       CASE WHEN h.age THEN 'canonical' ELSE 'own' END                AS age_from
  FROM unit_group_member m
  JOIN unit_group g ON g.id = m.group_id
  CROSS JOIN LATERAL (
        SELECT mu.*
          FROM map_unit mu
         WHERE mu.dataset_id = m.dataset_id
           AND mu.unit_code_norm = m.unit_code_norm
         ORDER BY coalesce(octet_length(mu.description), 0) = 0,
                  map_unit_source_rank(mu.description_source)
         LIMIT 1
       ) own
  LEFT JOIN unit_text_variant v ON v.group_id = m.group_id AND v.text_variant = m.text_variant
  LEFT JOIN map_unit c ON c.id = v.canonical_map_unit_id
  CROSS JOIN LATERAL (
        SELECT c.id IS NOT NULL AND c.id <> own.id
               AND coalesce(own.geomaterial_method, '') NOT IN ('source', 'manual')
               AND c.geomaterial_std IS NOT NULL AS geo,
               c.id IS NOT NULL AND c.id <> own.id
               AND coalesce(own.age_method, '') NOT IN ('source', 'manual')
               AND c.age_max_ma IS NOT NULL AS age
       ) h;

-- ==========================
-- seam_pair / seam_match Tables, seam_match_directed View
-- Map units facing each other across the shared edge of two touching sheets
-- from one publisher (#223, migrations/028_seam_match.sql), written by
-- seam_match.py. Each pair once, dataset_a::text < dataset_b::text; codes are
-- unit_code_norm. share_a: the fraction of code_a's seam edge on sheet A
-- (edge_a_m) that faces code_b on sheet B; share_b the same from B's side.
-- ==========================
CREATE TABLE seam_pair (
    dataset_a UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    dataset_b UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    publisher VARCHAR(512) NOT NULL,
    scale_a INTEGER,                         -- scale denominators, NULL if unstated
    scale_b INTEGER,
    tolerance_m REAL NOT NULL,               -- as used: a steady offset between the outlines is added
    offset_m REAL,                           -- median gap between the outlines along the seam
    edge_length_m REAL NOT NULL,             -- the bboxes' shared edge
    seam_length_a_m REAL NOT NULL,           -- each footprint's edge facing the other; 0: they don't meet
    seam_length_b_m REAL NOT NULL,
    method_version SMALLINT NOT NULL,        -- seam_match.METHOD_VERSION
    computed_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_a, dataset_b),
    CHECK (dataset_a::text < dataset_b::text)
);
CREATE INDEX idx_seam_pair_b ON seam_pair(dataset_b);
CREATE INDEX idx_seam_pair_publisher ON seam_pair(publisher);

CREATE TABLE seam_match (
    dataset_a UUID NOT NULL,
    code_a VARCHAR(255) NOT NULL,
    dataset_b UUID NOT NULL,
    code_b VARCHAR(255) NOT NULL,
    shared_length_m REAL NOT NULL CHECK (shared_length_m >= 0),
    share_a REAL NOT NULL CHECK (share_a BETWEEN 0 AND 1),
    share_b REAL NOT NULL CHECK (share_b BETWEEN 0 AND 1),
    edge_a_m REAL NOT NULL,
    edge_b_m REAL NOT NULL,
    PRIMARY KEY (dataset_a, code_a, dataset_b, code_b),
    FOREIGN KEY (dataset_a, dataset_b) REFERENCES seam_pair(dataset_a, dataset_b) ON DELETE CASCADE
);
CREATE INDEX idx_seam_match_b ON seam_match(dataset_b, code_b);

CREATE VIEW seam_match_directed AS
SELECT dataset_a AS dataset_id, code_a AS unit_code_norm,
       dataset_b AS other_dataset_id, code_b AS other_unit_code_norm,
       shared_length_m, share_a AS share, share_b AS other_share,
       edge_a_m AS edge_m, edge_b_m AS other_edge_m
  FROM seam_match
UNION ALL
SELECT dataset_b, code_b, dataset_a, code_a,
       shared_length_m, share_b, share_a, edge_b_m, edge_a_m
  FROM seam_match;

-- ==========================
-- model_run / map_unit_extraction Tables
-- Structured records from unit descriptions (#236, #241; see
-- migrations/033_model_extraction.sql): one schema-v1 record per map_unit
-- row, hand-labelled ('human', #243) or written by a model run of
-- rocktalk/nlp/extract.py ('model', #239). summary is what the API serves;
-- the thickness, environment and hazard columns are promoted from it for
-- GET /units's filters.
-- ==========================
CREATE TABLE model_run (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    model VARCHAR(64) NOT NULL,              -- the model's name
    version VARCHAR(160) NOT NULL,           -- <name>-<corpus version>-<git sha>
    corpus_version VARCHAR(64),              -- the training corpus (#234)
    artifact_uri VARCHAR(1024),              -- s3://<bucket>/nlp/models/<name>/<version>/
    scope JSONB,                             -- the run's --dataset-id / --publisher
    git_commit VARCHAR(40),                  -- the pipeline commit that ran it
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,                 -- NULL: running, or it died
    rows_written INTEGER NOT NULL DEFAULT 0,
    stats JSONB,                             -- texts read, values dropped, write-backs
    notes TEXT
);
CREATE INDEX idx_model_run_version ON model_run(version);

CREATE TABLE map_unit_extraction (
    map_unit_id UUID PRIMARY KEY REFERENCES map_unit(id) ON DELETE CASCADE,
    label_source VARCHAR(8) NOT NULL CHECK (label_source IN ('human', 'model')),
    model_run_id INTEGER REFERENCES model_run(id),
    scheme_version VARCHAR(16) NOT NULL,
    record JSONB NOT NULL,                   -- the schema-v1 record as written
    summary JSONB NOT NULL,                  -- what the API serves (nlp/record.py)
    input_sha256 CHAR(64) NOT NULL,          -- the text it was made from
    thickness_min_m REAL,
    thickness_max_m REAL,
    environments TEXT[] NOT NULL DEFAULT '{}',
    hazards TEXT[] NOT NULL DEFAULT '{}',
    values_kept SMALLINT NOT NULL DEFAULT 0,     -- values that passed the checks
    values_dropped SMALLINT NOT NULL DEFAULT 0,  -- and those that didn't
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK ((label_source = 'model') = (model_run_id IS NOT NULL)),
    CHECK (thickness_min_m IS NULL OR thickness_max_m IS NULL
           OR thickness_min_m <= thickness_max_m)
);
CREATE INDEX idx_map_unit_extraction_run ON map_unit_extraction(model_run_id);
CREATE INDEX idx_map_unit_extraction_thickness ON map_unit_extraction(thickness_max_m);
CREATE INDEX idx_map_unit_extraction_environments
    ON map_unit_extraction USING GIN (environments);
CREATE INDEX idx_map_unit_extraction_hazards ON map_unit_extraction USING GIN (hazards);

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
COMMENT ON COLUMN map_unit.no_description IS 'No description text: map_unit_best''s first sort key, stored for idx_map_unit_best (migration 031)';
COMMENT ON VIEW map_unit_best IS 'Best map_unit row per (dataset, unit): described rows first, then by description_source priority';
COMMENT ON TABLE feature_unit_codes IS 'Distinct unit codes per dataset feature parquet, normalised (issue #7)';
COMMENT ON VIEW feature_unit_match IS 'Best map_unit_best match per feature unit code: a described match first, then exact, fold, component; then a borrowed description (#224)';
COMMENT ON VIEW unit_join_coverage IS 'Per-dataset unit-code join coverage: the acceptance metric (issue #7); borrowed descriptions counted apart (#224)';
COMMENT ON TABLE unit_description_borrow IS 'Codes with no description of their own that borrow the same unit''s from a neighboring sheet (#224)';
COMMENT ON TABLE unit_description_borrow_verdict IS 'Reviewers'' right / wrong calls on borrowed descriptions (#224)';
COMMENT ON TABLE record_status IS 'Per-record triage status: auto roll-up or manual (issue #9)';
COMMENT ON VIEW record_triage IS 'Every ngmdb_item with file counts and triage status';
COMMENT ON TABLE api_key IS 'API keys for the bbox report API, stored as SHA-256 hashes';
COMMENT ON TABLE app_user IS 'Users who log in through the identity provider; a row is made on their first request (#188)';
COMMENT ON TABLE data_release IS 'Published snapshots of the API''s tables, parquets and tiles; is_current is what the API serves (#192)';
COMMENT ON TABLE metadata_terms IS 'Use and access constraints stated by each downloaded metadata file (issue #182)';
COMMENT ON TABLE publisher_terms IS 'Each publisher''s website terms and the decision for restricted ones (issue #182)';
COMMENT ON TABLE dataset_terms IS 'Terms class per ingested dataset: public_domain, attribution, restricted or unknown (issue #182)';
COMMENT ON TABLE report IS 'Report jobs (POST /reports): parameters, status, and the result file in S3';
COMMENT ON TABLE unit_group IS 'One publisher''s occurrences of the same map unit across neighboring sheets (#220)';
COMMENT ON TABLE unit_group_member IS 'Occurrences (dataset_id, unit_code_norm) in a unit_group, with their text variant and joining link';
COMMENT ON TABLE unit_pair_verdict IS 'Reviewed verdicts on pairs of occurrences; group_units.py honours them on every run';
COMMENT ON TABLE unit_text_variant IS 'The canonical copy of each unit group text variant, and why it was picked (#221)';
COMMENT ON TABLE unit_canonical_choice IS 'Reviewer picks: this occurrence stands for its text variant (#221)';
COMMENT ON VIEW map_unit_canonical IS 'Per grouped occurrence: own best row, its text variant''s canonical row, and the variant''s shared harmonised values (#221)';
COMMENT ON TABLE seam_pair IS 'Touching sheet pairs from one publisher whose seam was computed (#223)';
COMMENT ON TABLE seam_match IS 'Map units facing each other across a shared sheet edge, with the share of each one''s seam edge (#223)';
COMMENT ON VIEW seam_match_directed IS 'seam_match in both directions';
COMMENT ON TABLE model_run IS 'One run of nlp/extract.py: which model wrote map_unit_extraction rows (#236)';
COMMENT ON TABLE map_unit_extraction IS 'Schema-v1 record per map_unit row, hand-labelled or from a model run (#236, #241)';
