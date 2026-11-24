-- 027_unit_canonical.sql
-- One canonical description per text variant of a unit group, and one set
-- of harmonised values (#221, part of #219). Apply after 026_unit_group.sql
-- (#220): these tables reference unit_group.
--
-- A unit group joins one map unit's occurrences, (dataset_id, unit_code_norm),
-- across neighboring sheets. Members whose texts are the same or nearly the
-- same share a text_variant. rocktalk/canonical_units.py picks, for each
-- variant, the copy that stands for it. The pick is always an existing
-- map_unit row; no text is written. rocktalk/canonical.py has the rules: a
-- reviewer's choice, then source tier (structured tables, then PDF text,
-- then OCR), then text quality, then the medoid, then the newest publication.
--
--   unit_text_variant      one row per (group, text variant): the canonical
--                          occurrence, its map_unit row, and why it won. The
--                          variant whose canonical labels the whole group
--                          (name, code and age in summaries) has
--                          is_group_label, and its row is also written to
--                          unit_group.canonical_map_unit_id.
--   unit_canonical_choice  a reviewer's pick: this occurrence stands for its
--                          text variant. Keyed on the occurrence, not on a
--                          group or a map_unit id, so it survives #220's
--                          rebuilds and re-ingests.
--   map_unit_canonical     one row per grouped occurrence: its own best row,
--                          the canonical row of its variant, and the
--                          harmonised values the variant shares. #222 serves
--                          from it.
--
-- map_unit rows are never changed. A same_unit group keeps each variant's
-- own text and values; only copies of one text share them.
--
-- Staleness: a re-ingest deletes and re-inserts map_unit rows, which nulls
-- canonical_map_unit_id (ON DELETE SET NULL), and a #220 rebuild deletes
-- that publisher's groups and with them these rows (ON DELETE CASCADE).
-- Until canonical_units.py runs again, map_unit_canonical falls back to
-- each occurrence's own row. Run it after group_units.py, scoped the same:
--
--   uv run python rocktalk/group_units.py run --publisher "<publisher>"
--   uv run python rocktalk/canonical_units.py run --publisher "<publisher>"

SET lock_timeout = '5s';

CREATE TABLE unit_text_variant (
    group_id INTEGER NOT NULL REFERENCES unit_group(id) ON DELETE CASCADE,
    text_variant SMALLINT NOT NULL CHECK (text_variant >= 1),
    -- The canonical occurrence, and its map_unit_best row when picked.
    canonical_dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    canonical_unit_code_norm VARCHAR(255) NOT NULL,
    canonical_map_unit_id UUID REFERENCES map_unit(id) ON DELETE SET NULL,
    members SMALLINT NOT NULL CHECK (members >= 1),
    -- The criterion that decided the pick (canonical.REASONS), and a short
    -- trace of every step that narrowed the candidates.
    reason VARCHAR(16) NOT NULL
        CHECK (reason IN ('manual', 'source_rank', 'text_quality', 'medoid', 'newest',
                          'tie', 'only_copy')),
    reason_detail TEXT,
    quality REAL CHECK (quality BETWEEN 0 AND 1),   -- the canonical copy's text quality
    -- The copies state different numbers (a thickness, an elevation): the
    -- canonical text may not fit every sheet.
    numbers_differ BOOLEAN NOT NULL DEFAULT FALSE,
    is_group_label BOOLEAN NOT NULL DEFAULT FALSE,
    label_reason VARCHAR(16)
        CHECK (label_reason IN ('only_variant', 'source_rank', 'members', 'text_quality',
                                'newest', 'anchor')),
    method_version VARCHAR(32) NOT NULL,     -- canonical.METHOD_VERSION
    picked_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (group_id, text_variant),
    CHECK (is_group_label = (label_reason IS NOT NULL))
);
CREATE INDEX idx_unit_text_variant_canonical ON unit_text_variant(canonical_map_unit_id)
    WHERE canonical_map_unit_id IS NOT NULL;
CREATE UNIQUE INDEX idx_unit_text_variant_label ON unit_text_variant(group_id)
    WHERE is_group_label;

CREATE TABLE unit_canonical_choice (
    dataset_id UUID NOT NULL REFERENCES Dataset(id) ON DELETE CASCADE,
    unit_code_norm VARCHAR(255) NOT NULL,
    note TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, unit_code_norm)
);

-- Keyed reads (WHERE dataset_id = ANY(...) AND unit_code_norm = ANY(...))
-- stay on indexes: unit_group_member's primary key, then a LATERAL lookup of
-- the occurrence's best row on idx_map_unit_dataset_code_source (the same
-- order as map_unit_best, whose DISTINCT ON a join can't push keys into),
-- then primary keys.
CREATE VIEW map_unit_canonical AS
SELECT m.dataset_id,
       m.unit_code_norm,
       m.group_id,
       g.publisher,
       g.kind                                          AS group_kind,
       m.text_variant,
       own.id                                          AS map_unit_id,
       coalesce(c.id, own.id)                          AS canonical_map_unit_id,
       coalesce(c.id, own.id) = own.id                 AS is_canonical,
       v.reason                                        AS canonical_reason,
       (SELECT count(*) FROM unit_group_member x
         WHERE x.group_id = m.group_id AND x.text_variant = m.text_variant)::int
                                                       AS variant_members,
       (SELECT count(DISTINCT x.text_variant) FROM unit_group_member x
         WHERE x.group_id = m.group_id)::int           AS group_variants,
       coalesce(v.numbers_differ, FALSE)               AS numbers_differ,
       CASE WHEN c.id IS NULL THEN own.name ELSE c.name END               AS canonical_name,
       CASE WHEN c.id IS NULL THEN own.description ELSE c.description END AS canonical_description,
       g.canonical_map_unit_id                         AS group_label_map_unit_id,
       -- One set of harmonised values per text variant: the canonical row's,
       -- except where the member's own value came from its source or a
       -- reviewer, or the canonical row has none.
       CASE WHEN h.geo THEN c.geomaterial_std      ELSE own.geomaterial_std      END AS geomaterial_std,
       CASE WHEN h.geo THEN c.geomaterial_std_hkey ELSE own.geomaterial_std_hkey END AS geomaterial_std_hkey,
       CASE WHEN h.geo THEN c.geomaterial_method   ELSE own.geomaterial_method   END AS geomaterial_method,
       CASE WHEN h.geo THEN c.geomaterial_score    ELSE own.geomaterial_score    END AS geomaterial_score,
       CASE WHEN h.geo THEN 'canonical' ELSE 'own' END                               AS geomaterial_from,
       CASE WHEN h.age THEN c.age_max_ma   ELSE own.age_max_ma   END AS age_max_ma,
       CASE WHEN h.age THEN c.age_min_ma   ELSE own.age_min_ma   END AS age_min_ma,
       CASE WHEN h.age THEN c.age_max_name ELSE own.age_max_name END AS age_max_name,
       CASE WHEN h.age THEN c.age_min_name ELSE own.age_min_name END AS age_min_name,
       CASE WHEN h.age THEN c.age_method   ELSE own.age_method   END AS age_method,
       CASE WHEN h.age THEN c.age_score    ELSE own.age_score    END AS age_score,
       CASE WHEN h.age THEN 'canonical' ELSE 'own' END                AS age_from
  FROM unit_group_member m
  JOIN unit_group g ON g.id = m.group_id
  CROSS JOIN LATERAL (
        SELECT mu.*
          FROM map_unit mu
         WHERE mu.dataset_id = m.dataset_id
           AND mu.unit_code_norm = m.unit_code_norm
         ORDER BY coalesce(octet_length(mu.description), 0) = 0,
                  map_unit_source_rank(mu.description_source)
         LIMIT 1
       ) own
  LEFT JOIN unit_text_variant v ON v.group_id = m.group_id AND v.text_variant = m.text_variant
  LEFT JOIN map_unit c ON c.id = v.canonical_map_unit_id
  CROSS JOIN LATERAL (
        SELECT c.id IS NOT NULL AND c.id <> own.id
               AND coalesce(own.geomaterial_method, '') NOT IN ('source', 'manual')
               AND c.geomaterial_std IS NOT NULL AS geo,
               c.id IS NOT NULL AND c.id <> own.id
               AND coalesce(own.age_method, '') NOT IN ('source', 'manual')
               AND c.age_max_ma IS NOT NULL AS age
       ) h;

COMMENT ON TABLE unit_text_variant IS 'The canonical copy of each unit group text variant, and why it was picked (#221)';
COMMENT ON TABLE unit_canonical_choice IS 'Reviewer picks: this occurrence stands for its text variant (#221)';
COMMENT ON VIEW map_unit_canonical IS 'Per grouped occurrence: own best row, its text variant''s canonical row, and the variant''s shared harmonised values (#221)';
