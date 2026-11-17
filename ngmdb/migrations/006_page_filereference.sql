-- 006_page_filereference.sql
-- Lets one FileReference belong to several destination pages.
--
-- FileReference.url is UNIQUE and FileReference.source_page_id holds one
-- page. Two landing pages can resolve to the same file: MBMG OF-441
-- maps A, B and C are three citation pages that all hand out
-- bitterroot_48k.zip. The second and third inserts hit ON CONFLICT DO
-- NOTHING, so those pages got no FileReference. They never joined to
-- their dataset, and resolve_links re-resolved them on every run.
--
-- page_filereference records every (destination page, file) pair.
-- FileReference.source_page_id stays as "first page that produced this
-- URL".
--
-- The dataset_file view keeps 005's catalog_match branch; only the
-- non-catalog branch now joins through page_filereference.

CREATE TABLE IF NOT EXISTS page_filereference (
    page_id           UUID NOT NULL REFERENCES Page(id) ON DELETE CASCADE,
    filereference_id  UUID NOT NULL REFERENCES FileReference(id) ON DELETE CASCADE,
    created_at        TIMESTAMP DEFAULT NOW(),
    PRIMARY KEY (page_id, filereference_id)
);

CREATE INDEX IF NOT EXISTS idx_page_filereference_fr ON page_filereference(filereference_id);

INSERT INTO page_filereference (page_id, filereference_id)
SELECT source_page_id, id FROM FileReference WHERE source_page_id IS NOT NULL
ON CONFLICT DO NOTHING;

CREATE OR REPLACE VIEW dataset_file AS
SELECT d.id          AS dataset_id,
       pf.filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM dataset d
  JOIN link l                ON l.source_page_id = d.source_page_id
  JOIN page_filereference pf ON pf.page_id = l.destination_page_id
  JOIN filereference fr      ON fr.id = pf.filereference_id
 WHERE fr.catalog_key IS NULL
UNION ALL
SELECT d.id          AS dataset_id,
       fr.id         AS filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM dataset d
  JOIN link l           ON l.source_page_id = d.source_page_id
  JOIN catalog_match cm ON cm.seed_page_id = d.source_page_id
                       AND cm.destination_page_id = l.destination_page_id
                       AND cm.status = 'matched'
  JOIN filereference fr ON fr.resolver = cm.resolver
                       AND fr.catalog_key = cm.catalog_key;

COMMENT ON TABLE page_filereference IS
    'Destination page -> FileReference; one file may be resolved from several pages';
COMMENT ON VIEW dataset_file IS
    'Dataset -> FileReference via seed page -> Link -> destination page -> page_filereference (or catalog_match for shared catalog pages)';
