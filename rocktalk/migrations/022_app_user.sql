-- 022_app_user.sql
-- Users who log in through the identity provider, and API keys that belong
-- to them (#188).
--
-- The API checks a login token (rocktalk/api/auth.py) and, on the user's
-- first request, gives them a row here, keyed by the token's issuer and
-- subject: the provider's own id for the user, which never changes.
-- Per-user limit overrides come with #189; there are no plans, since
-- RockTalk is free and sponsor-funded (#181).
--
-- The API's rocktalk_api role is read-only by default (deploy/api_role.sql).
-- It gets INSERT on app_user alone, and opens a read-write transaction to use it.
--
-- Apply this before deploying the code that needs it: the API's key check
-- joins app_user.

SET lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS app_user (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    -- The token's iss: the identity provider (user pool) that vouches for the user.
    idp_issuer TEXT NOT NULL,
    -- The token's sub: the provider's id for the user.
    idp_subject TEXT NOT NULL,
    -- From the provider when the row is made; NULL if it didn't say.
    email TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    UNIQUE (idp_issuer, idp_subject)
);

-- Who a key belongs to. NULL for keys made with rocktalk/api_keys.py and no
-- --user. Deleting a user deletes their keys.
ALTER TABLE api_key
    ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES app_user (id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS api_key_user_id_idx ON api_key (user_id);

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'rocktalk_api') THEN
        GRANT INSERT ON app_user TO rocktalk_api;
    END IF;
END
$$;

COMMENT ON TABLE app_user IS 'Users who log in through the identity provider; a row is made on their first request (#188)';
