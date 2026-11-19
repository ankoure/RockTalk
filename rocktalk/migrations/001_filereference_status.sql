-- 001_filereference_status.sql
-- Adds lifecycle + storage bookkeeping columns to FileReference so the
-- downloader worker can pick up pending rows, record S3 location, and
-- retry failures without re-running the crawler.

ALTER TABLE FileReference
    ADD COLUMN IF NOT EXISTS status VARCHAR(32) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','downloading','downloaded','failed','skipped','deferred_arcgis')),
    ADD COLUMN IF NOT EXISTS storage_key VARCHAR(1024),
    ADD COLUMN IF NOT EXISTS resolver VARCHAR(64),
    ADD COLUMN IF NOT EXISTS last_error TEXT,
    ADD COLUMN IF NOT EXISTS attempts INT NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_filereference_status ON FileReference(status);
