-- 024_report.sql
-- Report jobs (#185). POST /reports records a job here, with the data release
-- the API is serving, and puts it on the report queue (SQS). The Lambda
-- worker (rocktalk/api/lambda_worker.py, #186) runs it on that release,
-- writes the result to s3://$BUCKET_NAME/reports/<id>/result.json.gz, and
-- updates the row. GET /reports/{id} hands out a presigned link to the
-- result. rocktalk/api/report_store.py has the queries; its report_table
-- must match this.
--
-- The API and the worker connect as rocktalk_api, which is read-only by
-- default (default_transaction_read_only, deploy/api_role.sql). It gets
-- INSERT and UPDATE on this table, and its report writes open their
-- transactions with SET TRANSACTION READ WRITE. Every other table stays
-- read-only to it, apart from inserting app_user rows (022).
--
-- Status: queued -> running -> done | failed. A job SQS will retry goes back
-- to queued with the error. One the worker never finished is marked failed
-- the next time the API reads it (REPORT_JOB_GIVE_UP_S).
--
-- Owner: the user (a login token, or an API key a user owns), else the API
-- key. owner_id is whichever it is, so one index serves both.
--
-- Apply before deploying the code that needs it: POST /reports writes here,
-- and the worker updates rows here.

SET lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS report (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    owner_id UUID NOT NULL,             -- user_id if set, else api_key_id
    user_id UUID REFERENCES app_user (id) ON DELETE CASCADE,
    api_key_id UUID REFERENCES api_key (id),
    kind TEXT NOT NULL,                 -- 'report'; #187 may add outputs
    params JSONB NOT NULL,              -- as validated: minx..maxy, classification, geometry
    -- SHA-256 of kind, params and data_release: identical reports share it.
    params_hash CHAR(64) NOT NULL,
    -- The release it reads (#192); NULL: the pipeline's tables, before any
    -- release is published.
    data_release TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    attempts SMALLINT NOT NULL DEFAULT 0,  -- times the worker has started it
    result_key TEXT,                    -- reports/<id>/result.json.gz
    result_bytes BIGINT,                -- gzipped
    -- Set when the result is another report's file (identical parameters
    -- and data), so nothing was computed.
    reused_from UUID REFERENCES report (id),
    error TEXT,
    -- What running it cost.
    files_read INTEGER,                 -- candidate parquets queried
    features_in_bbox BIGINT,
    peak_rss_bytes BIGINT,              -- the worker's peak; a warm Lambda's spans its jobs
    CHECK (owner_id = coalesce(user_id, api_key_id))
);

-- GET /reports: the caller's reports, newest first.
CREATE INDEX IF NOT EXISTS report_owner_created_idx ON report (owner_id, created_at DESC);
-- One queued or running copy of a report per owner: a repeated submit
-- (ON CONFLICT DO NOTHING) gets the existing one.
CREATE UNIQUE INDEX IF NOT EXISTS report_active_uniq
    ON report (owner_id, params_hash) WHERE status IN ('queued', 'running');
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
