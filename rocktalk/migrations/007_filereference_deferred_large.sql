-- 007_filereference_deferred_large.sql
-- Adds status 'deferred_large': download_worker.py leaves files bigger than
-- MAX_DOWNLOAD_BYTES unfetched (e.g. USGS DR-1210's 10.7 GB zip, issue #14).
-- The size, when known, is in file_size and the reason in last_error.

ALTER TABLE FileReference DROP CONSTRAINT IF EXISTS filereference_status_check;
ALTER TABLE FileReference
    ADD CONSTRAINT filereference_status_check
        CHECK (status IN ('pending','downloading','downloaded','failed','skipped',
                          'deferred_arcgis','deferred_large'));
