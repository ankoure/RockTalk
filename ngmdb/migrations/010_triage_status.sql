-- 010_triage_status.sql
-- Explicit, queryable status for records that don't yield files (issue #9).
--
--   page.resolve_status   now 'resolved' or one of the triage statuses below
--                         (was resolved | no_files | webmap_only | shared_page
--                         | unobtainable | error). shared_page becomes
--                         needs_catalog_match; error/unobtainable rows are
--                         cleared so the next resolve_links.py run classifies
--                         them.
--   page.resolve_http_status, resolve_evidence_url
--                         HTTP status and the URL that shows the problem
--   filereference.failure_status
--                         classified reason a download failed
--   record_status         one status per NGMDB record, rolled up by
--                         triage_status.py (source='auto') or entered by hand
--                         (source='manual', never overwritten)
--   record_triage         view: every ngmdb_item with file counts and status
--
-- Triage statuses:
--   needs_catalog_match  shared/generic page; files must come from a catalog resolver
--   login_required       login wall (HTTP 401 or a login form)
--   blocked              WAF/bot challenge, HTTP 403, or robots.txt disallows us
--   dead_link            HTTP 404/410, DNS failure, unregistered DOI, deleted ArcGIS item
--   paywalled            store page or price list; no free download
--   webmap_only          only an interactive web map/app, no downloadable data
--   raster_only          only scanned images were downloaded
--   no_link              the fact page has no outbound links
--   out_of_scope         not a map product (manual)
--   relocated            files found at a new location (manual or relocator)
--   unreachable          TLS failure, timeout, 5xx, unsupported scheme; may be transient
--   no_files             page loads but links no downloadable files
--
-- Acceptance query (0 once resolve + download + rollup have run):
--   SELECT count(*) FROM record_triage WHERE triage_state = 'untriaged';

ALTER TABLE Page
    ADD COLUMN IF NOT EXISTS resolve_http_status INT,
    ADD COLUMN IF NOT EXISTS resolve_evidence_url VARCHAR(2048);

ALTER TABLE Page DROP CONSTRAINT IF EXISTS page_resolve_status_check;
UPDATE Page SET resolve_status = 'needs_catalog_match' WHERE resolve_status = 'shared_page';
UPDATE Page SET resolve_status = NULL WHERE resolve_status IN ('error', 'unobtainable');
ALTER TABLE Page ADD CONSTRAINT page_resolve_status_check
    CHECK (resolve_status IN (
        'resolved',
        'needs_catalog_match','login_required','blocked','dead_link','paywalled',
        'webmap_only','raster_only','no_link','out_of_scope','relocated',
        'unreachable','no_files'));

ALTER TABLE FileReference
    ADD COLUMN IF NOT EXISTS failure_status VARCHAR(32);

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

-- Files reachable by a record: through its links' destination pages
-- (page_filereference), or through catalog_match for shared catalog pages
-- (the same two branches as dataset_file).
CREATE OR REPLACE VIEW record_triage AS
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

COMMENT ON TABLE record_status IS 'Per-record triage status: auto roll-up or manual (issue #9)';
COMMENT ON VIEW record_triage IS 'Every ngmdb_item with file counts and triage status';
