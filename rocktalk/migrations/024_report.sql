-- 024_report.sql
-- Report jobs (#185): POST /reports queues a report, the worker
-- (rocktalk/api/worker.py) runs it and writes the result to
-- s3://$BUCKET_NAME/reports/<id>/result.json.gz, and GET /reports/{id} hands
-- out a presigned link to it. rocktalk/api/reports.py has the queries;
-- its report_table must match this.
--
-- The API's rocktalk_api role is read-only by default
-- (default_transaction_read_only, deploy/api_role.sql). It gets INSERT and
-- UPDATE on this table only, and its report writes open their transactions
-- with SET TRANSACTION READ WRITE. Every other table stays read-only to it.
--
-- Status: queued -> running -> done | failed. A worker claims the oldest
-- queued row with FOR UPDATE SKIP LOCKED, stamps a fresh claim_id, and
-- updates heartbeat_at while it runs. Every later write names that
-- claim_id, so a worker whose claim was swept away (no heartbeat for
-- REPORT_JOB_STALE_S) can't overwrite the rerun.

CREATE TABLE IF NOT EXISTS report (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    -- Owner: the API key that submitted it. #188 adds user_id.
    api_key_id UUID NOT NULL REFERENCES api_key (id),
    kind TEXT NOT NULL,                 -- 'bbox_report'; #187 adds outputs
    params JSONB NOT NULL,              -- as validated: minx..maxy, classification, geometry
    -- SHA-256 of kind, params and data_release: identical reports share it.
    params_hash CHAR(64) NOT NULL,
    data_release TEXT,                  -- NULL until #192
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    heartbeat_at TIMESTAMPTZ,
    attempts SMALLINT NOT NULL DEFAULT 0,
    claim_id UUID,
    result_key TEXT,                    -- reports/<id>/result.json.gz
    result_bytes BIGINT,                -- gzipped
    -- Set when the result is another report's file (identical parameters
    -- and data), so nothing was computed.
    reused_from UUID REFERENCES report (id),
    error TEXT,
    -- What running it cost.
    files_read INTEGER,                 -- candidate parquets queried
    features_in_bbox BIGINT,
    peak_rss_bytes BIGINT               -- the worker process's peak during the job
);

-- GET /reports: the caller's reports, newest first.
CREATE INDEX IF NOT EXISTS report_owner_created_idx ON report (api_key_id, created_at DESC);
-- The worker's claim.
CREATE INDEX IF NOT EXISTS report_queued_idx ON report (created_at) WHERE status = 'queued';
-- One queued or running copy of a report per owner: a repeated submit
-- (ON CONFLICT DO NOTHING) gets the existing one.
CREATE UNIQUE INDEX IF NOT EXISTS report_active_uniq
    ON report (api_key_id, params_hash) WHERE status IN ('queued', 'running');
-- Finished results that a new identical report can reuse.
CREATE INDEX IF NOT EXISTS report_done_hash_idx
    ON report (params_hash, finished_at DESC) WHERE status = 'done';

COMMENT ON TABLE report IS 'Report jobs (POST /reports): parameters, status, and the result file in S3';

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'rocktalk_api') THEN
        GRANT SELECT, INSERT, UPDATE ON report TO rocktalk_api;
    END IF;
END
$$;
