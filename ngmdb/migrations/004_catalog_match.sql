-- 004_catalog_match.sql
-- Per-record matches against shared catalog pages (issues #9, #21).
--
-- Some publishers' NGMDB links all point at one catalog page that lists
-- every publication (or at dead per-item pages under it). Resolving that
-- page attaches every file to every record. match_catalogs.py instead parses
-- the catalog, matches each seed (fact) page to its own entry, and inserts
-- that entry's FileReference rows with source_page_id = the *seed* page.
--
-- catalog_match records the outcome per (seed page, catalog), so unmatched
-- records have a queryable status and reason, not just zero files.

CREATE TABLE IF NOT EXISTS catalog_match (
    seed_page_id UUID NOT NULL REFERENCES page(id) ON DELETE CASCADE,
    catalog      VARCHAR(64)   NOT NULL,   -- e.g. 'indiana_dnr_aqsys'
    catalog_url  VARCHAR(2048) NOT NULL,
    entry_key    VARCHAR(255),             -- normalised county / quad / series
    method       VARCHAR(32),              -- 'title', 'url_slug', ...
    status       VARCHAR(32)   NOT NULL CHECK (status IN ('matched', 'unmatched')),
    reason       TEXT,
    checked_at   TIMESTAMP     NOT NULL DEFAULT NOW(),
    PRIMARY KEY (seed_page_id, catalog)
);

CREATE INDEX IF NOT EXISTS idx_catalog_match_status ON catalog_match(catalog, status);

COMMENT ON TABLE catalog_match IS
    'Per-record match of a seed page against a shared catalog page';

-- dataset_file gains a second branch: catalog-matched files hang directly
-- off the seed page, with no Link in between (via_link_id/anchor_text NULL).
CREATE OR REPLACE VIEW dataset_file AS
SELECT d.id          AS dataset_id,
       fr.id         AS filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM dataset d
  JOIN link l           ON l.source_page_id = d.source_page_id
  JOIN filereference fr ON fr.source_page_id = l.destination_page_id
UNION ALL
SELECT d.id          AS dataset_id,
       fr.id         AS filereference_id,
       NULL::uuid    AS via_link_id,
       NULL::varchar(512) AS anchor_text
  FROM dataset d
  JOIN filereference fr ON fr.source_page_id = d.source_page_id;

COMMENT ON VIEW dataset_file IS
    'Dataset -> FileReference via seed page -> Link -> destination page, '
    'plus catalog-matched files attached directly to the seed page';
