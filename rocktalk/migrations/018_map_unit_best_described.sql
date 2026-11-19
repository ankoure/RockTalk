-- 018_map_unit_best_described.sql
-- map_unit_best prefers a row that has a description (issue #41).
--
-- The best row per (dataset, unit) used to be the most trusted
-- description_source, described or not. That hides the description for
-- archetype B, where the GIS's own unit table names every unit but
-- describes none: NPS GRI <park>unit rows (lookup_table, rank 1) carry
-- GLG_NAME, AGE_TEXT and MJ_LITH, and the text is in the GRI PDF
-- (pdf_text, rank 4). Ranked by source alone, the PDF row never reached
-- map_unit_best, so unit_join_coverage counted those units undescribed and
-- GET /units showed the empty row.
--
-- Now a row with a description beats one without, and source rank decides
-- between rows that are both described (or both not). "Described" means a
-- non-empty description, tested with octet_length(), which reads the stored
-- length without detoasting the text. A btrim() test, like
-- feature_unit_match's, detoasts every description each time the coverage
-- views rebuild a dataset's best rows. That made unit_join_coverage about
-- 3x slower. The two tests differ only for whitespace-only descriptions,
-- and there are none, because the writers strip text.
--
-- GET /units applies the same order inline (rocktalk/api/search.py), using
-- only map_unit_source_rank(), so the API works before and after this runs.
--
-- On the data when this was written, 176 units in 15 datasets move from an
-- undescribed attribute or gems_dmu row to a described fgdc_metadata row.

CREATE OR REPLACE VIEW map_unit_best AS
SELECT DISTINCT ON (dataset_id, unit_code_norm) *
  FROM map_unit
 WHERE unit_code_norm IS NOT NULL
 ORDER BY dataset_id, unit_code_norm,
          coalesce(octet_length(description), 0) = 0,
          map_unit_source_rank(description_source);

COMMENT ON VIEW map_unit_best IS
    'Best map_unit row per (dataset, unit): described rows first, then by description_source priority';
