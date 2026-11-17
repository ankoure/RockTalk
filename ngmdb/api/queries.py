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
"""
