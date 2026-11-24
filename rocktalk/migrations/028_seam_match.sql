-- 028_seam_match.sql
-- Seam matching (#223, part of #219): which map units continue across the
-- shared edge of two touching sheets from one publisher. Written by
-- rocktalk/seam_match.py, which has the method.
--
--   seam_pair           one row per touching sheet pair computed, stored once:
--                       dataset_a::text < dataset_b::text (the order #220's
--                       unit_pair_verdict uses). seam_length_*_m is each
--                       sheet's edge that faces the other, measured from the
--                       footprints; under 10 tolerances means the sheets
--                       don't meet, or meet only at a corner, and the pair
--                       has no matches. offset_m is the median gap between
--                       the two outlines along the seam (a large one: a sheet
--                       drawn off, e.g. a datum shift). edge_length_m is the
--                       shared edge of the two bboxes, for comparison.
--   seam_match          per pair, per (code_a, code_b) that face each other
--                       across the seam. Codes are unit_code_norm.
--                       share_a: the fraction of code_a's seam edge on sheet A
--                       (edge_a_m) that faces code_b on sheet B; share_b the
--                       same from B's side. shared_length_m is the mean of
--                       the length measured on each side.
--   seam_match_directed seam_match in both directions, for lookups from either
--                       occurrence: "does unit_code_norm on dataset_id
--                       continue onto other_dataset_id?"
--
-- Overlapping sheet pairs get no rows. Nothing here changes map_unit.

CREATE TABLE seam_pair (
    dataset_a UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    dataset_b UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    publisher VARCHAR(512) NOT NULL,
    scale_a INTEGER,                         -- scale denominators, NULL if unstated
    scale_b INTEGER,
    tolerance_m REAL NOT NULL,               -- as used: a steady offset between the outlines is added
    offset_m REAL,                           -- median gap between the outlines along the seam
    edge_length_m REAL NOT NULL,             -- the bboxes' shared edge
    seam_length_a_m REAL NOT NULL,           -- each footprint's edge facing the other
    seam_length_b_m REAL NOT NULL,
    method_version SMALLINT NOT NULL,        -- seam_match.METHOD_VERSION
    computed_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_a, dataset_b),
    CHECK (dataset_a::text < dataset_b::text)
);
CREATE INDEX idx_seam_pair_b ON seam_pair(dataset_b);
CREATE INDEX idx_seam_pair_publisher ON seam_pair(publisher);

CREATE TABLE seam_match (
    dataset_a UUID NOT NULL,
    code_a VARCHAR(255) NOT NULL,
    dataset_b UUID NOT NULL,
    code_b VARCHAR(255) NOT NULL,
    shared_length_m REAL NOT NULL CHECK (shared_length_m >= 0),
    share_a REAL NOT NULL CHECK (share_a BETWEEN 0 AND 1),
    share_b REAL NOT NULL CHECK (share_b BETWEEN 0 AND 1),
    edge_a_m REAL NOT NULL,
    edge_b_m REAL NOT NULL,
    PRIMARY KEY (dataset_a, code_a, dataset_b, code_b),
    FOREIGN KEY (dataset_a, dataset_b) REFERENCES seam_pair(dataset_a, dataset_b) ON DELETE CASCADE
);
CREATE INDEX idx_seam_match_b ON seam_match(dataset_b, code_b);

CREATE VIEW seam_match_directed AS
SELECT dataset_a AS dataset_id, code_a AS unit_code_norm,
       dataset_b AS other_dataset_id, code_b AS other_unit_code_norm,
       shared_length_m, share_a AS share, share_b AS other_share,
       edge_a_m AS edge_m, edge_b_m AS other_edge_m
  FROM seam_match
UNION ALL
SELECT dataset_b, code_b, dataset_a, code_a,
       shared_length_m, share_b, share_a, edge_b_m, edge_a_m
  FROM seam_match;

COMMENT ON TABLE seam_pair IS 'Touching sheet pairs from one publisher whose seam was computed (#223)';
COMMENT ON TABLE seam_match IS 'Map units facing each other across a shared sheet edge, with the share of each one''s seam edge (#223)';
COMMENT ON VIEW seam_match_directed IS 'seam_match in both directions';
