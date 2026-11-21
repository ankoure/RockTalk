-- 020_feature_unit_match_described.sql
-- feature_unit_match prefers a described match over method order
-- (issues #16, #34).
--
-- A feature code used to take its first match in method order: exact,
-- fold, component, component_fold. When the GIS's own unit table lists a
-- composite label as a unit of its own, that is an exact match, so the view
-- stopped there even when the row only names the unit and the label's parts
-- are described:
--
--   UGS names-only datasets: the GIS lists 'Qlgb/Qafo' with a name and an
--     age. The booklet PDF describes 'Qlgb' and 'Qafo'. 206 Utah codes are
--     like this.
--   SDGS Mt Coolidge GQ24K-37: 'Xqss - Inferred' has its own name-only row;
--     'Xqss' is described by the map sheet.
--
-- Now a described match beats an undescribed one, and method order decides
-- between matches that are both described (or both not). Within a method, a
-- composite's parts go in label order (WITH ORDINALITY). Before this the
-- order of the parts was left to the planner.
--
-- Only composite labels change. A code with an exact match can't take a
-- different row by fold: when the folded code is unambiguous, the only row
-- with it is the exact one. So for a code that isn't a composite, the
-- described match is still the exact match. A composite whose own row is
-- described keeps that row.
--
-- "Described" is the test has_description always used: a non-blank
-- description and a ParagraphStyle that isn't a heading.
--
-- The API labels polygons by the same rule (rocktalk/api/search.py,
-- _unit_resolver), and unit_coverage.match_code is the Python copy, used by
-- ingest_features.py --local and the tests. GET /features/at now shows the
-- described part's row for such a composite ('Qlgb'), not the composite's
-- name-only row. The composite row keeps its polygons for GET /units.
--
-- CREATE OR REPLACE keeps the view's columns, so unit_join_coverage, which
-- selects from it, needs no change.

CREATE OR REPLACE VIEW feature_unit_match AS
SELECT f.dataset_id,
       f.unit_code_raw,
       f.unit_code_norm,
       f.queried,
       f.n_features,
       m.map_unit_id,
       m.match_method,
       m.matched_code,
       coalesce(m.described, FALSE) AS has_description
  FROM feature_unit_codes f
  LEFT JOIN LATERAL (
      SELECT mu.id AS map_unit_id, mu.unit_code_norm AS matched_code,
             k.method AS match_method,
             (length(btrim(coalesce(mu.description, ''))) > 0
              AND coalesce(mu.paragraph_style, '') NOT ILIKE 'heading%') AS described
        FROM (
              SELECT 1 AS rank, 0::bigint AS part, 'exact' AS method,
                     f.unit_code_norm AS key, FALSE AS folded
              UNION ALL SELECT 2, 0, 'fold', f.unit_code_fold, TRUE
              UNION ALL SELECT 3, p.n, 'component', p.c, FALSE
                          FROM unnest(f.components) WITH ORDINALITY AS p(c, n)
              UNION ALL SELECT 4, p.n, 'component_fold', lower(p.c), TRUE
                          FROM unnest(f.components) WITH ORDINALITY AS p(c, n)
             ) k
        JOIN map_unit_best mu
          ON mu.dataset_id = f.dataset_id
         AND ((NOT k.folded AND mu.unit_code_norm = k.key)
              OR (k.folded AND mu.unit_code_fold = k.key
                  AND (SELECT count(*) FROM map_unit_best m2
                        WHERE m2.dataset_id = f.dataset_id
                          AND m2.unit_code_fold = k.key) = 1))
       ORDER BY described DESC, k.rank, k.part
       LIMIT 1
  ) m ON TRUE;

COMMENT ON VIEW feature_unit_match IS
    'Best map_unit_best match per feature unit code: a described match first, then exact, fold, component';
