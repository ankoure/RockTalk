-- 004_catalog_match.sql
-- Shared catalog pages (one page listing files for many publications, e.g.
-- the MGS quadrangle table) need per-record matching. Without it every file
-- on the page reaches every dataset whose seed links the page.
--
-- * filereference.catalog_key: set by catalog resolvers to the entry a file
--   belongs to. NULL for every other resolver.
-- * catalog_match: one row per (seed page, catalog page). Matched rows carry
--   the entry key and method; unmatched rows carry a reason, so the record
--   has an explicit status instead of silently getting zero files.
-- * dataset_file: files with a catalog_key only reach datasets whose seed
--   page was matched to that key.

ALTER TABLE FileReference
    ADD COLUMN IF NOT EXISTS catalog_key VARCHAR(255);

CREATE TABLE IF NOT EXISTS catalog_match (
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

CREATE UNIQUE INDEX IF NOT EXISTS idx_catalog_match_seed_dest
    ON catalog_match(seed_page_id, destination_page_id);
CREATE INDEX IF NOT EXISTS idx_catalog_match_dest_key
    ON catalog_match(destination_page_id, catalog_key);

CREATE OR REPLACE VIEW dataset_file AS
SELECT d.id          AS dataset_id,
       fr.id         AS filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM dataset d
  JOIN link l           ON l.source_page_id = d.source_page_id
  JOIN filereference fr ON fr.source_page_id = l.destination_page_id
 WHERE fr.catalog_key IS NULL
    OR EXISTS (
        SELECT 1 FROM catalog_match cm
         WHERE cm.seed_page_id = d.source_page_id
           AND cm.destination_page_id = l.destination_page_id
           AND cm.catalog_key = fr.catalog_key
    );

COMMENT ON TABLE catalog_match IS
    'Per-record match of a seed page to one entry of a shared catalog page';
