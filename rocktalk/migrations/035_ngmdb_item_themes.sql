-- 035_ngmdb_item_themes.sql
-- The geologic themes NGMDB tags a catalog entry with.
--
-- seed_ngmdb_items.py used to ask the catalog for surficial geology only
-- (geologictheme=geolgensur). It now seeds bedrock geology too (geolgenbed)
-- and records which of NGMDB's five geologic themes each entry is tagged
-- with:
--
--   themes   sorted, any of: bedrock, engineering, other, structure,
--            surficial. '{bedrock}', '{bedrock,surficial}',
--            '{bedrock,structure}', ...
--
-- Two of them are geologic maps: bedrock and surficial. An entry tagged with
-- one of those two gets that classification at backfill
-- (backfill_datasets.classify), and when its package holds a map of each,
-- the ingester makes the tagged one the record's own dataset
-- (ingest_features.record_theme). The other three tags are kept for
-- reference.
--
-- Rows seeded before this migration have '{}' until seed_ngmdb_items.py runs
-- again; '{}' reads as "not known", and everything behaves as before.

ALTER TABLE ngmdb_item
    ADD COLUMN IF NOT EXISTS themes TEXT[] NOT NULL DEFAULT '{}';

COMMENT ON COLUMN ngmdb_item.themes IS
    'NGMDB geologic themes of the entry (bedrock, engineering, other, structure, surficial); empty when not known';
