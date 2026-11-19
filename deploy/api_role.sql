-- Read-only login role for the deployed API (docs/deploy.md). The API only
-- reads (dataset, map_unit, map_unit_best, unit_join_coverage, and api_key to
-- check keys); the scripts keep using the admin role. Run once, then give the
-- role a password:
--
--   psql "$CONNECTION_STRING" -f deploy/api_role.sql
--   psql "$CONNECTION_STRING" -c '\password ngmdb_api'
--
-- Run it as the role that runs the migrations (on Crunchy Bridge, postgres):
-- ALTER DEFAULT PRIVILEGES only covers tables that role creates later.
-- Safe to re-run.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ngmdb_api') THEN
        CREATE ROLE ngmdb_api LOGIN;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ngmdb_api', current_database());
END
$$;

-- Every transaction is read-only, and a runaway query is cancelled instead of
-- holding a connection on the shared database. (/coverage takes about a
-- minute, so it fails under this role; the deployment leaves it off.)
ALTER ROLE ngmdb_api SET default_transaction_read_only = on;
ALTER ROLE ngmdb_api SET statement_timeout = '30s';
ALTER ROLE ngmdb_api SET search_path = ngmdb, public;

GRANT USAGE ON SCHEMA ngmdb TO ngmdb_api;
GRANT SELECT ON ALL TABLES IN SCHEMA ngmdb TO ngmdb_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA ngmdb GRANT SELECT ON TABLES TO ngmdb_api;
