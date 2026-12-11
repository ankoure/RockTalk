-- 034_report_outputs.sql
-- The files a report job makes besides its JSON (#187): the polygons in the
-- box as GeoPackage, GeoJSON or a zipped shapefile, and the summary page
-- (rocktalk/api/outputs.py). POST /reports takes them as params.formats.
-- The Lambda worker uploads each to s3://$BUCKET_NAME/reports/<id>/<name>
-- and records them here, and GET /reports/{id} signs a link to each.
--
-- outputs, null for a report without formats:
--
--   {"files": [{"format": "gpkg", "name": "geology.gpkg",
--               "key": "reports/<id>/geology.gpkg",
--               "content_type": "application/geopackage+sqlite3",
--               "bytes": 213000}, ...],
--    "withheld": ["<dataset id>", ...],   -- maps the polygon files leave out (#182)
--    "features": 1109,                    -- polygons in the box
--    "seconds": 6.6}
--
-- A report reused from an identical one (reused_from) copies its outputs,
-- whose keys are under the original's id.
--
-- rocktalk_api's grants on report (024) are table-wide, so they cover the
-- new column. Apply before deploying the code that reads it: the API selects
-- every column of report.

SET lock_timeout = '5s';

ALTER TABLE report ADD COLUMN IF NOT EXISTS outputs JSONB;

COMMENT ON COLUMN report.outputs IS
    'The files params.formats asked for: {files: [{format, name, key, content_type, bytes}], withheld: [dataset ids], features, seconds}';
