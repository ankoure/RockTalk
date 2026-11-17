-- 011_harmonize_map_unit.sql
-- Controlled lithology (GeMS GeoMaterial) and numeric age per map unit
-- (issue #12), filled by ngmdb/harmonize_units.py.
--
-- The source columns stay as ingested: geomaterial / geomaterial_confidence
-- hold whatever the source called it (GeMS GeoMaterial, NCGMP09
-- GeneralLithology, GRI MJ_LITH, UGS 'Composition; Genesis'), age_text the
-- source age. The new columns hold the harmonised values:
--
--   geomaterial_std        GeMS GeoMaterialDict term (ngmdb/harmonize/vocab)
--   geomaterial_std_hkey   its HierarchyKey ('01.01.01.03'), for parent-level grouping
--   geomaterial_method     source | rule | llm | manual
--   geomaterial_score      0-1 confidence of the harmonised value
--   geomaterial_evidence   what decided it (field value, matched phrase, LLM spans)
--   age_max_ma, age_min_ma oldest / youngest bound in Ma (ICS 2023/09 chart)
--   age_max_name, age_min_name  interval names setting each bound
--   age_method, age_score, age_evidence  as for geomaterial
--
-- Rows with method 'manual' are never overwritten by harmonize_units.py.

ALTER TABLE map_unit
    ADD COLUMN IF NOT EXISTS geomaterial_std TEXT,
    ADD COLUMN IF NOT EXISTS geomaterial_std_hkey VARCHAR(32),
    ADD COLUMN IF NOT EXISTS geomaterial_method VARCHAR(16)
        CHECK (geomaterial_method IN ('source', 'rule', 'llm', 'manual')),
    ADD COLUMN IF NOT EXISTS geomaterial_score REAL
        CHECK (geomaterial_score BETWEEN 0 AND 1),
    ADD COLUMN IF NOT EXISTS geomaterial_evidence TEXT,
    ADD COLUMN IF NOT EXISTS age_max_ma DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS age_min_ma DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS age_max_name VARCHAR(64),
    ADD COLUMN IF NOT EXISTS age_min_name VARCHAR(64),
    ADD COLUMN IF NOT EXISTS age_method VARCHAR(16)
        CHECK (age_method IN ('source', 'rule', 'llm', 'manual')),
    ADD COLUMN IF NOT EXISTS age_score REAL
        CHECK (age_score BETWEEN 0 AND 1),
    ADD COLUMN IF NOT EXISTS age_evidence TEXT,
    ADD COLUMN IF NOT EXISTS harmonized_at TIMESTAMP;

ALTER TABLE map_unit DROP CONSTRAINT IF EXISTS map_unit_age_order_check;
ALTER TABLE map_unit ADD CONSTRAINT map_unit_age_order_check
    CHECK (age_min_ma IS NULL OR age_max_ma IS NULL OR age_min_ma <= age_max_ma);

CREATE INDEX IF NOT EXISTS idx_map_unit_geomaterial_std ON map_unit(geomaterial_std);
CREATE INDEX IF NOT EXISTS idx_map_unit_age ON map_unit(age_max_ma, age_min_ma);

-- map_unit_best is SELECT *, which Postgres expands when the view is created;
-- re-create it so the new columns show up.
CREATE OR REPLACE VIEW map_unit_best AS
SELECT DISTINCT ON (dataset_id, unit_code_norm) *
  FROM map_unit
 WHERE unit_code_norm IS NOT NULL
 ORDER BY dataset_id, unit_code_norm,
          CASE description_source
              WHEN 'gems_dmu'      THEN 0
              WHEN 'lookup_table'  THEN 1
              WHEN 'attribute'     THEN 2
              WHEN 'fgdc_metadata' THEN 3
              WHEN 'pdf_text'      THEN 4
              WHEN 'llm_extracted' THEN 5
              WHEN 'pdf_ocr'       THEN 6
              ELSE 7
          END;

COMMENT ON COLUMN map_unit.geomaterial_std IS 'GeMS GeoMaterial term (issue #12)';
COMMENT ON COLUMN map_unit.age_max_ma IS 'Oldest age bound, Ma (ICS chart)';
COMMENT ON COLUMN map_unit.age_min_ma IS 'Youngest age bound, Ma (ICS chart)';
