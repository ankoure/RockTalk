-- 030_unit_description_borrow.sql
-- Describe a code from the same unit on a neighboring sheet, counted apart
-- from native coverage (issue #224, part of #219).
--
-- 14,000 feature codes have no description on their own sheet. For about
-- 2,000 of them, a neighboring sheet from the same publisher describes a
-- unit with the same code. The code alone doesn't make it the same unit:
-- AZGS reuses Qo and Qy2 for different units on neighboring maps, and UGS
-- Kc is the Castlegate Sandstone on one 1:100k sheet and the Cedar Mountain
-- Formation on the next. So a code borrows only with more evidence:
--
--   group  its own row (a name, no text) is in a unit group (#220), which
--          only names that agree put it in. It borrows the group's
--          canonical row (#221), else the group's nearest described member.
--   seam   it has no name, and its polygons continue across the shared
--          edge into the same code on the touching sheet (#223's
--          seam_match). It borrows that occurrence's text, or its group's
--          canonical row.
--
-- rocktalk/borrow_descriptions.py decides, from those tables, and writes
-- unit_description_borrow. Nothing is copied: a row points at the map_unit
-- row whose text is served, so map_unit holds only what each sheet says.
--
--   unit_description_borrow          one row per borrowing code, keyed like
--                                    feature_unit_codes: (dataset_id,
--                                    unit_code_norm)
--   unit_description_borrow_verdict  reviewers' right / wrong calls on a
--                                    (code, lender) pair. A run never
--                                    borrows what a reviewer called wrong.
--
-- feature_unit_match gets two columns at the end: borrowed_map_unit_id and
-- borrowed_via, set only for a code with no description of its own. Its
-- other columns don't change, so unit_join_coverage's native counts
-- (codes_with_description, description_rate) can't change either. When a
-- later re-ingest gives the sheet its own text, has_description turns true
-- and the borrowed columns go NULL: the sheet's own text wins without a
-- rerun.
--
-- unit_join_coverage gets two columns at the end:
--   codes_described_via_group     codes with no description of their own
--                                 that borrow one
--   description_rate_with_groups  (codes_with_description +
--                                 codes_described_via_group) /
--                                 codes_in_features
--
-- A borrow row's lender row (map_unit_id) goes with it when that row is
-- deleted, as a re-ingest of the lending sheet does. borrow_descriptions.py
-- run, scoped to the publisher, puts it back.
--
-- The views are replaced under a lock: a corpus-wide coverage scan holds
-- map_unit_best for minutes. lock_timeout makes this fail fast instead of
-- queueing every reader behind it.

SET lock_timeout = '10s';

CREATE TABLE IF NOT EXISTS unit_description_borrow (
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm VARCHAR(255) NOT NULL,      -- feature_unit_codes.unit_code_norm
    map_unit_id UUID NOT NULL                  -- the row whose text is served
        REFERENCES map_unit(id) ON DELETE CASCADE,
    donor_dataset_id UUID NOT NULL             -- the occurrence that links them:
        REFERENCES Dataset(id) ON DELETE CASCADE,  -- the group member or the seam
    donor_unit_code_norm VARCHAR(255) NOT NULL,     -- neighbor
    evidence VARCHAR(16) NOT NULL CHECK (evidence IN ('group', 'seam')),
    score REAL,                                -- seam: the smaller of the two shares
    group_id INTEGER,                          -- unit_group.id (#220) at run time; no
                                               -- FK, since a rerun rebuilds groups
    method_version SMALLINT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, unit_code_norm),
    CHECK (donor_dataset_id <> dataset_id)
);
CREATE INDEX IF NOT EXISTS idx_unit_description_borrow_map_unit
    ON unit_description_borrow(map_unit_id);
CREATE INDEX IF NOT EXISTS idx_unit_description_borrow_donor
    ON unit_description_borrow(donor_dataset_id);

CREATE TABLE IF NOT EXISTS unit_description_borrow_verdict (
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm VARCHAR(255) NOT NULL,
    lender_dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    lender_unit_code_norm VARCHAR(255) NOT NULL,
    verdict VARCHAR(8) NOT NULL CHECK (verdict IN ('right', 'wrong')),
    note TEXT,
    reviewed_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, unit_code_norm, lender_dataset_id, lender_unit_code_norm)
);

CREATE OR REPLACE VIEW feature_unit_match AS
SELECT f.dataset_id,
       f.unit_code_raw,
       f.unit_code_norm,
       f.queried,
       f.n_features,
       m.map_unit_id,
       m.match_method,
       m.matched_code,
       coalesce(m.described, FALSE) AS has_description,
       b.map_unit_id AS borrowed_map_unit_id,
       b.evidence AS borrowed_via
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
  ) m ON TRUE
  -- Last: a code with no description of its own borrows one, if the lender
  -- row still has text (#224). One primary-key lookup per undescribed code.
  LEFT JOIN LATERAL (
      SELECT bd.map_unit_id, bd.evidence
        FROM unit_description_borrow bd
        JOIN map_unit lu ON lu.id = bd.map_unit_id
       WHERE NOT coalesce(m.described, FALSE)
         AND bd.dataset_id = f.dataset_id
         AND bd.unit_code_norm = f.unit_code_norm
         AND coalesce(octet_length(lu.description), 0) > 0
         AND coalesce(lu.paragraph_style, '') NOT ILIKE 'heading%'
  ) b ON TRUE;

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
           FILTER (WHERE fm.map_unit_id IS NULL)                                  AS unmatched_codes,
       count(DISTINCT fm.unit_code_norm)
           FILTER (WHERE NOT fm.has_description
                     AND fm.borrowed_map_unit_id IS NOT NULL)                     AS codes_described_via_group,
       round(count(DISTINCT fm.unit_code_norm)
                 FILTER (WHERE fm.has_description
                            OR fm.borrowed_map_unit_id IS NOT NULL)::numeric
             / nullif(count(DISTINCT fm.unit_code_norm), 0), 4)                   AS description_rate_with_groups
  FROM feature_unit_match fm
 GROUP BY fm.dataset_id;

COMMENT ON TABLE unit_description_borrow IS
    'Codes with no description of their own that borrow the same unit''s from a neighboring sheet (#224)';
COMMENT ON TABLE unit_description_borrow_verdict IS
    'Reviewers'' right / wrong calls on borrowed descriptions (#224)';
COMMENT ON VIEW feature_unit_match IS
    'Best map_unit_best match per feature unit code: a described match first, then exact, fold, component; then a borrowed description (#224)';
COMMENT ON VIEW unit_join_coverage IS
    'Per-dataset unit-code join coverage: the acceptance metric (issue #7); borrowed descriptions counted apart (#224)';

RESET lock_timeout;
