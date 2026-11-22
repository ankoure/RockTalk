-- 023_data_release.sql
-- Data releases (#192): the API serves a published snapshot, not the tables
-- the pipeline writes.
--
-- rocktalk/publish_release.py copies the tables the API reads into a schema
-- of their own (release_<id>), copies the feature parquets to keys nothing
-- overwrites, and builds a tile archive from that copy. This table lists the
-- releases. The one with is_current is what the API serves: it puts the
-- release's schema at the front of its search_path for each transaction
-- (rocktalk/api/releases.py). Switching releases, or rolling one back, is
-- `publish_release.py switch <id>`.
--
-- A release row is never deleted. Reports record the release that answered
-- them (#185), so pruning drops a release's schema and files and marks the
-- row 'pruned' instead.
--
-- The API's read-only rocktalk_api role reads this table through the default
-- privileges that deploy/pipeline_role.sql sets. Creating the release
-- schemas needs CREATE on the database, which deploy/pipeline_role.sql now
-- grants to rocktalk_pipeline.

CREATE TABLE IF NOT EXISTS data_release (
    -- UTC time the build started, YYYYMMDD-HHMMSS.
    id VARCHAR(32) PRIMARY KEY,
    -- release_<id with _ for ->: the release's tables.
    schema_name VARCHAR(63) NOT NULL UNIQUE,
    status VARCHAR(16) NOT NULL DEFAULT 'building'
        CHECK (status IN ('building', 'ready', 'failed', 'pruned')),
    is_current BOOLEAN NOT NULL DEFAULT FALSE,
    -- The release's PMTiles archive in the bucket.
    tiles_key VARCHAR(1024),
    -- When the tables were read (the snapshot's transaction start).
    snapshot_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ready_at TIMESTAMPTZ,
    -- When it last became current, and when it last stopped being current.
    current_since TIMESTAMPTZ,
    retired_at TIMESTAMPTZ,
    -- The pipeline commit that built it.
    git_commit VARCHAR(40),
    -- Row counts, parquet bytes and the like, for listings.
    stats JSONB,
    -- Why it failed, or a note given at publish time.
    notes TEXT,
    CHECK (NOT is_current OR status = 'ready')
);

-- At most one current release.
CREATE UNIQUE INDEX IF NOT EXISTS idx_data_release_current
    ON data_release(is_current) WHERE is_current;

COMMENT ON TABLE data_release IS
    'Published snapshots of the API''s tables, parquets and tiles; is_current is what the API serves (#192)';
