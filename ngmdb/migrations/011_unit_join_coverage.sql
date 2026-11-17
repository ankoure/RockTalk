-- 011_unit_join_coverage.sql
-- Unit-code join coverage per dataset (issue #7): the acceptance metric
-- every source issue reports.
--
--   map_unit.unit_code_fold   lower-cased unit_code_norm; fallback match only
--   feature_unit_codes        distinct unit codes in each dataset's feature
--                             parquet, written by the ingester (and by
--                             coverage.py --refresh for older datasets)
--   feature_unit_match        view: each feature code's best map_unit match
--   unit_join_coverage        view: one coverage row per dataset
--
-- Codes are normalised in Python (ngmdb/unit_codes.py), never in SQL, so the
-- join is plain equality on unit_code_norm. Match order per feature code:
--   1 exact            unit_code_norm = map_unit_best.unit_code_norm
--   2 fold             lower-case equal, and only one map unit has that
--                      folded code (Tb / TB in the same DMU never fold-match)
--   3 component        a part of a composite label ('Qal/Tb' -> 'Qal')
--   4 component_fold   same, lower-cased, unambiguous
-- Heading rows have no code and never match. A code counts as "with
-- description" only if the matched unit's description is non-blank and its
-- ParagraphStyle is not a heading.
--
-- Existing map_unit rows were normalised with the old trim-only stand-in;
-- run `python ngmdb/unit_coverage.py --refresh` once to renormalise them and to
-- backfill feature_unit_codes for datasets ingested before this migration.

ALTER TABLE map_unit ADD COLUMN IF NOT EXISTS unit_code_fold VARCHAR(255);
UPDATE map_unit SET unit_code_fold = lower(unit_code_norm)
 WHERE unit_code_norm IS NOT NULL AND unit_code_fold IS NULL;
CREATE INDEX IF NOT EXISTS idx_map_unit_dataset_fold ON map_unit(dataset_id, unit_code_fold);

-- map_unit_best is SELECT *; recreate so it carries unit_code_fold.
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

CREATE TABLE IF NOT EXISTS feature_unit_codes (
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_raw VARCHAR(255) NOT NULL,   -- as found in the unit column
    unit_code_norm VARCHAR(255) NOT NULL,  -- unit_codes.normalize_unit_code
    unit_code_fold VARCHAR(255) NOT NULL,
    queried BOOLEAN NOT NULL DEFAULT FALSE,
    components TEXT[] NOT NULL DEFAULT '{}',  -- parts of a composite label
    unit_column VARCHAR(128),
    n_features INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, unit_code_raw)
);
CREATE INDEX IF NOT EXISTS idx_feature_unit_codes_norm
    ON feature_unit_codes(dataset_id, unit_code_norm);

CREATE OR REPLACE VIEW feature_unit_match AS
SELECT f.dataset_id,
       f.unit_code_raw,
       f.unit_code_norm,
       f.queried,
       f.n_features,
       m.map_unit_id,
       m.match_method,
       m.matched_code,
       (m.map_unit_id IS NOT NULL
        AND length(btrim(coalesce(m.description, ''))) > 0
        AND coalesce(m.paragraph_style, '') NOT ILIKE 'heading%') AS has_description
  FROM feature_unit_codes f
  LEFT JOIN LATERAL (
      SELECT mu.id AS map_unit_id, mu.unit_code_norm AS matched_code,
             mu.description, mu.paragraph_style, k.method AS match_method
        FROM (
              SELECT 1 AS rank, 'exact' AS method, f.unit_code_norm AS key, FALSE AS folded
              UNION ALL SELECT 2, 'fold', f.unit_code_fold, TRUE
              UNION ALL SELECT 3, 'component', c, FALSE FROM unnest(f.components) c
              UNION ALL SELECT 4, 'component_fold', lower(c), TRUE FROM unnest(f.components) c
             ) k
        JOIN map_unit_best mu
          ON mu.dataset_id = f.dataset_id
         AND ((NOT k.folded AND mu.unit_code_norm = k.key)
              OR (k.folded AND mu.unit_code_fold = k.key
                  AND (SELECT count(*) FROM map_unit_best m2
                        WHERE m2.dataset_id = f.dataset_id
                          AND m2.unit_code_fold = k.key) = 1))
       ORDER BY k.rank
       LIMIT 1
  ) m ON TRUE;

CREATE OR REPLACE VIEW unit_join_coverage AS
SELECT fm.dataset_id,
       count(DISTINCT fm.unit_code_norm)                                          AS codes_in_features,
       count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.map_unit_id IS NOT NULL) AS codes_matched,
       count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.has_description)        AS codes_with_description,
       round(count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.map_unit_id IS NOT NULL)::numeric
             / nullif(count(DISTINCT fm.unit_code_norm), 0), 4)                   AS match_rate,
       round(count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.has_description)::numeric
             / nullif(count(DISTINCT fm.unit_code_norm), 0), 4)                   AS description_rate,
       sum(fm.n_features)                                                         AS features,
       coalesce(sum(fm.n_features) FILTER (WHERE fm.map_unit_id IS NOT NULL), 0)  AS features_matched,
       count(DISTINCT fm.unit_code_norm) FILTER (WHERE fm.match_method <> 'exact') AS codes_matched_fallback,
       array_agg(DISTINCT fm.unit_code_norm ORDER BY fm.unit_code_norm)
           FILTER (WHERE fm.map_unit_id IS NULL)                                  AS unmatched_codes
  FROM feature_unit_match fm
 GROUP BY fm.dataset_id;

COMMENT ON TABLE feature_unit_codes IS 'Distinct unit codes per dataset feature parquet, normalised (issue #7)';
COMMENT ON VIEW feature_unit_match IS 'Best map_unit_best match per feature unit code: exact, fold, component';
COMMENT ON VIEW unit_join_coverage IS 'Per-dataset unit-code join coverage: the acceptance metric (issue #7)';
