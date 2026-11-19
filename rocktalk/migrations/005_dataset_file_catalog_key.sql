-- 005_dataset_file_catalog_key.sql
-- One catalog can be reached through several URLs. NGMDB links the OGS OGQ
-- catalog as `www.ou.edu/ogs`, `www.ou.edu/ogs/maps/ogq` and
-- `.../maps/ogq/`, and each URL is its own destination page. filereference.url
-- is unique, so when records on two of those pages match the same entry,
-- the entry's files are inserted once, under whichever page was resolved
-- first. In 004 the view required the file to hang off the seed's own
-- destination page, so the second record lost the files.
--
-- Catalog files now reach a dataset through its catalog_match row,
-- joined on (resolver, catalog_key), wherever the file row was inserted.
-- Files without a catalog_key keep the plain link join.

CREATE OR REPLACE VIEW dataset_file AS
SELECT d.id          AS dataset_id,
       fr.id         AS filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM dataset d
  JOIN link l           ON l.source_page_id = d.source_page_id
  JOIN filereference fr ON fr.source_page_id = l.destination_page_id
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

CREATE INDEX IF NOT EXISTS idx_filereference_resolver_catalog_key
    ON filereference(resolver, catalog_key)
    WHERE catalog_key IS NOT NULL;
