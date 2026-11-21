-- 020_dataset_split.sql
-- One dataset per map of a multi-map container (issue #157).
--
-- DGGS DDS 24 (NGMDB 119219) is one AK GeMS gdb holding 74 maps, with a
-- DMU keyed on (product_id, map_unit). Unit codes repeat across its maps
-- with different meanings, and map units join features on (dataset, code),
-- so ingest_features.py now splits such a container into one dataset row
-- per map:
--
--   * a map's row has the container's source_page_id and a source_layer
--     '<map_scope>=<map id>' ('product_id={5830E828-...}'), with its own
--     parquet, map_unit and feature_unit_codes rows. Its id is
--     uuid5(container id, source_layer), so a re-ingest rewrites it;
--   * the container's own row gets the new status 'split': no features,
--     nothing in unit_join_coverage, and none of the queries that read
--     'ingested' (API, tiles, tagger) or 'skipped' (PDF-only extraction)
--     rows picks it up.
--
-- idx_dataset_source_page_backfill already leaves rows with a source_layer
-- out; the new index keeps one row per (page, map).

ALTER TABLE dataset DROP CONSTRAINT IF EXISTS dataset_status_check;
ALTER TABLE dataset ADD CONSTRAINT dataset_status_check
    CHECK (status IN ('pending', 'ingested', 'failed', 'skipped', 'split'));

CREATE UNIQUE INDEX IF NOT EXISTS idx_dataset_source_page_layer
    ON dataset(source_page_id, source_layer) WHERE source_layer IS NOT NULL;
