-- 019_map_unit_doc_text.sql
-- A description_source for text read from Word documents (issue #29).
--
-- Nebraska CSD publishes many quads' description of map units as
-- <Quad>_Geologic_Units.doc / .docx (csd_units.py). That text is neither a
-- PDF's text layer nor OCR, so it gets its own source, ranked with
-- pdf_text: both are text the publisher typed, located by csd_units.py
-- (source_locator {"paragraphs": [first, last]} for Word files).
--
-- Numbered 019 because 018 is taken by #41 (map_unit_best_described). This
-- migration doesn't touch map_unit_best: the view orders by
-- map_unit_source_rank(), which is redefined here.

ALTER TABLE map_unit DROP CONSTRAINT IF EXISTS map_unit_description_source_check;
ALTER TABLE map_unit ADD CONSTRAINT map_unit_description_source_check
    CHECK (description_source IN (
        'attribute', 'gems_dmu', 'lookup_table', 'fgdc_metadata',
        'pdf_text', 'doc_text', 'pdf_ocr', 'llm_extracted', 'manual'));

CREATE OR REPLACE FUNCTION map_unit_source_rank(src TEXT) RETURNS INT
LANGUAGE SQL IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE src
        WHEN 'gems_dmu'      THEN 0
        WHEN 'lookup_table'  THEN 1
        WHEN 'attribute'     THEN 2
        WHEN 'fgdc_metadata' THEN 3
        WHEN 'pdf_text'      THEN 4
        WHEN 'doc_text'      THEN 4
        WHEN 'llm_extracted' THEN 5
        WHEN 'pdf_ocr'       THEN 6
        ELSE 7
    END
$$;
