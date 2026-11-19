-- 009_map_unit.sql
-- One row per map unit (code, name, age, description, lithology), aligned to
-- the USGS GeMS DescriptionOfMapUnits, plus where each piece of text came
-- from (issue #3). The ingester (#4) fills it from GeMS / NCGMP09 DMU tables
-- (description_source='gems_dmu') and from family lookup tables such as NPS
-- GRI <park>unit and UGS *_GeoUnitsAttributes.csv ('lookup_table').
--
-- DMU heading rows (ParagraphStyle 'Heading...', no MapUnit) are kept with
-- unit_code_raw/unit_code_norm NULL so the row count matches the source and
-- the legend hierarchy survives. NULLs are distinct in the unique index, so
-- several headings per dataset coexist.
--
-- The schema-family crosswalk lives in rocktalk/detect_schema.py for now;
-- schema_family is a plain string ('gems', 'ncgmp09', 'nps_gri', 'ugs',
-- 'mbmg', 'sdgs', 'dogami_legacy', 'usgs_arcinfo', 'gems_partial').

ALTER TABLE Dataset ADD COLUMN IF NOT EXISTS schema_family VARCHAR(32);

CREATE TABLE IF NOT EXISTS map_unit (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,

    unit_code_raw VARCHAR(255),          -- exactly as found ('Qal?', 'Jgs', 'b''')
    unit_code_norm VARCHAR(255),         -- join key with features (#7 normaliser)
    name TEXT,
    full_name TEXT,
    age_text TEXT,
    description TEXT,                    -- full text, never truncated
    hierarchy_key VARCHAR(255),
    paragraph_style VARCHAR(255),        -- GeMS ParagraphStyle: unit vs heading
    geomaterial TEXT,
    geomaterial_confidence VARCHAR(64),

    description_source VARCHAR(32) NOT NULL
        CHECK (description_source IN (
            'attribute', 'gems_dmu', 'lookup_table', 'fgdc_metadata',
            'pdf_text', 'pdf_ocr', 'llm_extracted', 'manual')),
    source_filereference_id UUID REFERENCES FileReference(id) ON DELETE SET NULL,
    source_locator JSONB,                -- {"table": "DescriptionOfMapUnits", ...}
    extraction_confidence REAL CHECK (extraction_confidence BETWEEN 0 AND 1),
    schema_family VARCHAR(32),
    unit_kind VARCHAR(32) NOT NULL DEFAULT 'geologic'
        CHECK (unit_kind IN ('geologic', 'hydrostratigraphic')),

    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_map_unit_dataset_code_source
    ON map_unit(dataset_id, unit_code_norm, description_source);
CREATE INDEX IF NOT EXISTS idx_map_unit_dataset ON map_unit(dataset_id);

-- One description per (dataset, unit), by source priority. Headings excluded.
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

COMMENT ON TABLE map_unit IS 'Map unit descriptions per dataset, one row per (unit, description source)';
COMMENT ON VIEW map_unit_best IS 'Best map_unit row per (dataset, unit) by description_source priority';
