"""SQL templates for the bbox report API."""

CATALOG_SQL = """
SELECT id::text AS id, s3_feature_key, unit_column,
       title, authors, publisher, series, publication_date, map_scale,
       source_url, classification,
       bbox_minx, bbox_miny, bbox_maxx, bbox_maxy, feature_count
  FROM dataset
 WHERE status = 'ingested'
   AND s3_feature_key IS NOT NULL
   AND bbox_minx <= :maxx
   AND bbox_maxx >= :minx
   AND bbox_miny <= :maxy
   AND bbox_maxy >= :miny
   {classification_clause}
   {dataset_clause}
"""

# Optional CATALOG_SQL filters.
CLASSIFICATION_CLAUSE = "AND classification = :classification"
DATASET_CLAUSE = "AND id = ANY(CAST(:dataset_ids AS uuid[]))"

# Per-dataset unit-code join coverage (#7). {where} is "" or a dataset filter.
COVERAGE_SQL = """
SELECT c.dataset_id::text AS dataset_id, d.title, c.codes_in_features,
       c.codes_matched, c.codes_with_description,
       c.match_rate::float AS match_rate, c.description_rate::float AS description_rate,
       c.features, c.features_matched, c.codes_matched_fallback,
       coalesce(c.unmatched_codes, '{{}}') AS unmatched_codes,
       c.codes_described_via_group,
       c.description_rate_with_groups::float AS description_rate_with_groups
  FROM unit_join_coverage c
  JOIN dataset d ON d.id = c.dataset_id
 {where}
 ORDER BY c.match_rate NULLS FIRST, c.codes_in_features DESC
"""
