-- 016_api_key.sql
-- API keys for the bbox report API (docs/deploy.md).
--
-- Clients send a key in the X-API-Key header, and the API looks up its
-- SHA-256 hash here (rocktalk/api/auth.py). rocktalk/api_keys.py creates keys
-- (printing each one once), lists and revokes them. The deployed API's
-- read-only rocktalk_api role reads this table through the default privileges
-- that deploy/api_role.sql sets.

CREATE TABLE IF NOT EXISTS api_key (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    -- Who or what the key is for.
    name TEXT NOT NULL,
    -- The key's first characters, to tell keys apart in listings.
    key_prefix VARCHAR(16) NOT NULL,
    -- SHA-256 of the whole key, as hex.
    key_hash CHAR(64) NOT NULL UNIQUE,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMP
);

COMMENT ON TABLE api_key IS 'API keys for the bbox report API, stored as SHA-256 hashes';
