-- 003_dataset_file_view.sql
-- Maps each Dataset to the FileReference rows reachable from its seed page.
--
-- Dataset.source_page_id is the seed (fact) page, because Metadata hangs off
-- it. resolve_links.py attaches FileReference rows to *destination* pages
-- (FileReference.source_page_id = Link.destination_page_id). The two only
-- meet through the Link table:
--
--   seed page -> link -> destination page -> filereference
--
-- So "siblings" (e.g. the PDF and the GIS zip of one publication) are the
-- files that share a dataset_id in this view, not a FileReference
-- source_page_id. A shared destination URL (FileReference.url is UNIQUE)
-- fans out to every dataset whose seed page links it.
--
-- anchor_text is kept as a cheap role hint ("Publication" vs. "Shapefiles",
-- "GIS data", "File geodatabase version", ...).

CREATE OR REPLACE VIEW dataset_file AS
SELECT d.id          AS dataset_id,
       fr.id         AS filereference_id,
       l.id          AS via_link_id,
       l.anchor_text AS anchor_text
  FROM dataset d
  JOIN link l           ON l.source_page_id = d.source_page_id
  JOIN filereference fr ON fr.source_page_id = l.destination_page_id;

COMMENT ON VIEW dataset_file IS
    'Dataset -> FileReference via seed page -> Link -> destination page';
