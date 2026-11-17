-- 003_resolve_outcome.sql
-- Records how resolve_links.py handled each destination page, and lets
-- the downloader park oversized files.
--   page.resolved_url    final URL after unwrapping NGMDB count_pub_refs
--                        wrappers and following DOIs/handles (page.url
--                        keeps the original link target)
--   page.resolve_chain   JSONB list of hops from url to resolved_url:
--                        unwrap / doi / handle / redirect (with HTTP
--                        status, or error), for audit and triage (#9)
--   page.resolve_status  resolved | no_files | webmap_only | shared_page | error
--   page.resolve_error   why, when status = 'error' (or shared_page)
--   filereference.status gains 'deferred_large' (over MAX_DOWNLOAD_BYTES)

ALTER TABLE Page
    ADD COLUMN IF NOT EXISTS resolved_url VARCHAR(2048),
    ADD COLUMN IF NOT EXISTS resolve_chain JSONB,
    ADD COLUMN IF NOT EXISTS resolve_status VARCHAR(32),
    ADD COLUMN IF NOT EXISTS resolve_error TEXT,
    ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMP;

ALTER TABLE Page DROP CONSTRAINT IF EXISTS page_resolve_status_check;
ALTER TABLE Page ADD CONSTRAINT page_resolve_status_check
    CHECK (resolve_status IN ('resolved','no_files','webmap_only','shared_page','error'));

CREATE INDEX IF NOT EXISTS idx_page_resolve_status ON Page(resolve_status);

-- The inline CHECK from schema.sql / 001 is auto-named filereference_status_check.
ALTER TABLE FileReference DROP CONSTRAINT IF EXISTS filereference_status_check;
ALTER TABLE FileReference ADD CONSTRAINT filereference_status_check
    CHECK (status IN ('pending','downloading','downloaded','failed','skipped','deferred_arcgis','deferred_large'));
