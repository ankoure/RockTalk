-- 031_map_unit_search_io.sql
-- Make GET /units read fewer pages for a broad term (issue #201).
--
-- On 2026-11-24, 'sand' took 3 s on the live database, 2.7 s of it waiting
-- on disk. It matches 16,600 rows, and the plan's shared buffers hold 27 MB,
-- so for each match the search reads pages that no cache still holds:
--
--   1. To keep only the row map_unit_best would pick, the search asks
--      whether the same (dataset, unit) has a better row: described, then
--      a more trusted source. That needs each sibling's description length,
--      so it read the sibling from the table: 2.0 s.
--   2. ts_rank_cd needs each match's tsvector. A long description's
--      tsvector was stored out of line, in TOAST: 1.4 s.
--
-- So:
--
--   1. no_description stores map_unit_best's first sort key, and
--      idx_map_unit_best holds it next to the source. The check reads only
--      that index (an index-only scan; VACUUM keeps the visibility map that
--      lets it skip the table). It depends on builtins only, so nothing can
--      leave it stale. The source's rank stays a function of the column, so
--      map_unit_source_rank remains the one definition of that order.
--   2. description_tsv is stored MAIN: compressed, in the row, unless the
--      row couldn't fit on a page otherwise. The description itself stays
--      EXTENDED, so it goes out of line first.
--
-- Adding a stored generated column rewrites the table, which is also what
-- moves the existing tsvectors into their rows. The rewrite holds an ACCESS
-- EXCLUSIVE lock on map_unit until it finishes (4 s on a local copy of the
-- 72k rows), so map clicks and searches wait for it. lock_timeout makes it
-- give up rather than queue every reader behind a long query that already
-- holds map_unit (a coverage scan); the file can then simply be run again.
-- Run it with psql -f, not -1 or --single-transaction: VACUUM can't run
-- inside a transaction.
--
-- Data releases (#192) copy map_unit with LIKE ... INCLUDING ALL, so a release
-- published after this has the column (as a plain one), the index and
-- the storage setting. The API checks for the column (api/unit_groups.py),
-- so it serves data from before this migration the old way.

SET lock_timeout = '10s';

ALTER TABLE map_unit ALTER COLUMN description_tsv SET STORAGE MAIN;

ALTER TABLE map_unit ADD COLUMN IF NOT EXISTS no_description BOOLEAN
    GENERATED ALWAYS AS (coalesce(octet_length(description), 0) = 0) STORED;

CREATE INDEX IF NOT EXISTS idx_map_unit_best
    ON map_unit (dataset_id, unit_code_norm, no_description, description_source);

COMMENT ON COLUMN map_unit.no_description IS
    'No description text: map_unit_best''s first sort key, stored for idx_map_unit_best (migration 031)';

RESET lock_timeout;

VACUUM (ANALYZE) map_unit;
