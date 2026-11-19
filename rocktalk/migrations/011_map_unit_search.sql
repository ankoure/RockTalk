-- 011_map_unit_search.sql
-- Full-text search over map unit descriptions (issue #11).
--
-- description_tsv weights the unit's identity (code, name, full name) as A,
-- its age and geomaterial as B, and the free-text description as C, so a
-- unit *named* "Peoria Loess" outranks one whose description mentions loess
-- in passing. 'english' stemming for now; a geology-aware dictionary
-- (till/diamicton, alluvium/alluvial deposits) is an open question on #11.
--
-- pg_trgm on name backs the API's opt-in fuzzy formation-name match.
--
-- map_unit_source_rank() is the single definition of description-source
-- priority. map_unit_best orders by it, and GET /units uses it in a
-- NOT EXISTS so the search can hit the GIN index on map_unit directly
-- instead of materialising DISTINCT ON over the whole table.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

ALTER TABLE map_unit ADD COLUMN IF NOT EXISTS description_tsv tsvector
    GENERATED ALWAYS AS (
        setweight(to_tsvector('english'::regconfig,
            coalesce(unit_code_raw, '') || ' ' || coalesce(name, '') || ' ' ||
            coalesce(full_name, '')), 'A') ||
        setweight(to_tsvector('english'::regconfig,
            coalesce(age_text, '') || ' ' || coalesce(geomaterial, '')), 'B') ||
        setweight(to_tsvector('english'::regconfig,
            coalesce(description, '')), 'C')
    ) STORED;

CREATE INDEX IF NOT EXISTS idx_map_unit_description_tsv
    ON map_unit USING GIN (description_tsv);
CREATE INDEX IF NOT EXISTS idx_map_unit_name_trgm
    ON map_unit USING GIN (name gin_trgm_ops);

CREATE OR REPLACE FUNCTION map_unit_source_rank(src TEXT) RETURNS INT
LANGUAGE SQL IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE src
        WHEN 'gems_dmu'      THEN 0
        WHEN 'lookup_table'  THEN 1
        WHEN 'attribute'     THEN 2
        WHEN 'fgdc_metadata' THEN 3
        WHEN 'pdf_text'      THEN 4
        WHEN 'llm_extracted' THEN 5
        WHEN 'pdf_ocr'       THEN 6
        ELSE 7
    END
$$;

-- Re-create so SELECT * picks up description_tsv (appended last, so
-- CREATE OR REPLACE keeps the existing column order).
CREATE OR REPLACE VIEW map_unit_best AS
SELECT DISTINCT ON (dataset_id, unit_code_norm) *
  FROM map_unit
 WHERE unit_code_norm IS NOT NULL
 ORDER BY dataset_id, unit_code_norm, map_unit_source_rank(description_source);

COMMENT ON COLUMN map_unit.description_tsv IS 'Weighted english tsvector: code/name/full_name (A), age/geomaterial (B), description (C)';
COMMENT ON FUNCTION map_unit_source_rank(TEXT) IS 'Description-source priority; lower is more trusted';
