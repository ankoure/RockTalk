-- 015_map_unit_llm_at.sql
-- When the LLM last classified a map unit's GeoMaterial (issue #12).
--
-- harmonize_units.py sets it whenever the LLM answers for a unit, including
-- when the rule result scored higher and was kept. `run --llm --needs-llm`
-- skips units that have it, so a run stopped by a usage limit resumes where
-- it left off instead of asking about the same units again. Set it back to
-- NULL to have the LLM look at a unit again.

ALTER TABLE map_unit
    ADD COLUMN IF NOT EXISTS geomaterial_llm_at TIMESTAMP;

-- map_unit_best is SELECT *, which Postgres expands when the view is created;
-- re-create it so the new column shows up.
CREATE OR REPLACE VIEW map_unit_best AS
SELECT DISTINCT ON (dataset_id, unit_code_norm) *
  FROM map_unit
 WHERE unit_code_norm IS NOT NULL
 ORDER BY dataset_id, unit_code_norm, map_unit_source_rank(description_source);

COMMENT ON COLUMN map_unit.geomaterial_llm_at IS 'Last LLM GeoMaterial answer (issue #12)';
