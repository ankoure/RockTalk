-- 013_archive_member.sql
-- Member manifest of every downloaded archive (issue #5), so analytics can
-- find sidecar unit descriptions (lookup CSVs, plain-text DMUs, FGDC
-- metadata, pamphlet PDFs) without re-downloading.
--
--   source='local'   written by ingest_features.py after expanding the
--                    archive (nested zips appear under '<name>_unz/')
--   source='remote'  listed by download_worker.py from the zip central
--                    directory with HTTP Range reads, for files left
--                    'deferred_large' (e.g. USGS DR-1210, 10.7 GB)
--
-- kind is sidecars.sniff_kind(): csv | dbf_without_shp | mdb | xls | xlsx |
-- txt | xml-fgdc | xml | pdf | e00 | coverage-dir | gdb-dir | shp | raster |
-- archive | other. Coverage / gdb directories are one row each (size = sum).

CREATE TABLE IF NOT EXISTS archive_member (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    filereference_id UUID NOT NULL REFERENCES FileReference(id) ON DELETE CASCADE,
    path VARCHAR(2048) NOT NULL,
    size BIGINT,
    compressed_size BIGINT,
    kind VARCHAR(32) NOT NULL,
    source VARCHAR(16) NOT NULL DEFAULT 'local' CHECK (source IN ('local','remote')),
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_archive_member_ref_path
    ON archive_member(filereference_id, path);
CREATE INDEX IF NOT EXISTS idx_archive_member_kind ON archive_member(kind);
