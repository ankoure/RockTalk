-- 035_ngmdb_item_themes.sql
-- The geologic themes NGMDB tags a catalog entry with.
--
-- seed_ngmdb_items.py used to ask the catalog for surficial geology only
-- (geologictheme=geolgensur). It now asks for bedrock geology too
-- (geolgenbed) and records which of the two each entry is tagged with:
--
--   themes   '{surficial}', '{bedrock}' or '{bedrock,surficial}'
--
-- An entry tagged with one theme gets that classification at backfill
-- (backfill_datasets.classify), and when its package holds a map of each
-- theme, the ingester makes the tagged one the record's own dataset
-- (ingest_features.record_theme).
--
-- Rows seeded before this migration have '{}' until seed_ngmdb_items.py runs
-- again; '{}' reads as "not known", and everything behaves as before.

ALTER TABLE ngmdb_item
    ADD COLUMN IF NOT EXISTS themes TEXT[] NOT NULL DEFAULT '{}';

COMMENT ON COLUMN ngmdb_item.themes IS
    'NGMDB geologic themes of the entry: surficial, bedrock or both; empty when not known';
