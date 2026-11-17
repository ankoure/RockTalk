-- 004_triage_status.sql
-- Explicit, queryable status for records that don't yield files (issue #9).
--
--   page_status    why a destination page produced no FileReference rows
--                  (written by resolve_links.py from HTTP/resolver outcomes)
--   record_status  one status per NGMDB record, rolled up from page_status and
--                  download failures by triage_status.py (source='auto'), or
--                  entered by hand (source='manual', never overwritten)
--   catalog_entry  rows parsed from shared catalog pages (match_catalogs.py)
--   catalog_match  which catalog entry each record was matched to, and how
--   record_triage  view: every ngmdb_item with file counts and its status
--
-- FileReference.failure_status records the classified reason a download
-- failed (dead_link, blocked, ...) so the roll-up can explain it.
--
-- Acceptance query (should return 0 once resolve + download have run):
--   SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged';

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

CREATE TABLE IF NOT EXISTS page_status (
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

CREATE INDEX IF NOT EXISTS idx_page_status_status ON page_status(status);

CREATE TABLE IF NOT EXISTS record_status (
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

CREATE INDEX IF NOT EXISTS idx_record_status_status ON record_status(status);

ALTER TABLE FileReference
    ADD COLUMN IF NOT EXISTS failure_status VARCHAR(32);

CREATE TABLE IF NOT EXISTS catalog_entry (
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
CREATE TABLE IF NOT EXISTS catalog_match (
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

CREATE OR REPLACE VIEW record_triage AS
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

COMMENT ON TABLE page_status IS 'Why a destination page produced no FileReference rows (issue #9)';
COMMENT ON TABLE record_status IS 'Per-record triage status: auto roll-up or manual (issue #9)';
COMMENT ON TABLE catalog_entry IS 'Entries parsed from shared catalog pages by catalog_match extractors';
COMMENT ON TABLE catalog_match IS 'Record -> catalog entry matches (NULL entry = manual review)';
COMMENT ON VIEW record_triage IS 'Every ngmdb_item with file counts and triage status';
