-- Login role for the deployed API (docs/deploy.md), and for the report
-- worker (Lambda, #186). The API reads: the current data release's schema
-- (dataset, map_unit, map_unit_best, feature_unit_codes; #192), which
-- publish_release.py grants it as it publishes, and from rocktalk
-- data_release, api_key to check keys, and unit_join_coverage for /coverage.
-- It writes two things: a user's app_user row on their first request with a
-- login token (#188), and report jobs (#185), which the API inserts and the
-- worker updates. The scripts use rocktalk_pipeline
-- (deploy/pipeline_role.sql).
-- Run once, then give the role a password:
--
--   psql "$CONNECTION_STRING" -f deploy/api_role.sql
--   psql "$CONNECTION_STRING" -c '\password rocktalk_api'
--
-- Run it as the role that runs the migrations (on Crunchy Bridge, postgres):
-- ALTER DEFAULT PRIVILEGES only covers tables that role creates later.
-- deploy/pipeline_role.sql adds the same for tables rocktalk_pipeline creates.
-- Safe to re-run.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rocktalk_api') THEN
        CREATE ROLE rocktalk_api LOGIN;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO rocktalk_api', current_database());
END
$$;

-- Every transaction is read-only, and a runaway query is cancelled instead of
-- holding a connection on the shared database. (/coverage takes about a
-- minute, so it fails under this role; the deployment leaves it off.)
ALTER ROLE rocktalk_api SET default_transaction_read_only = on;
ALTER ROLE rocktalk_api SET statement_timeout = '30s';
ALTER ROLE rocktalk_api SET search_path = rocktalk, public;

GRANT USAGE ON SCHEMA rocktalk TO rocktalk_api;
GRANT SELECT ON ALL TABLES IN SCHEMA rocktalk TO rocktalk_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA rocktalk GRANT SELECT ON TABLES TO rocktalk_api;

-- New users (migration 022) and report jobs (migration 024). The API and the
-- worker open a READ WRITE transaction for these writes; everything else
-- they run stays read-only. Granted in the migrations too; repeated here for
-- a database built from schema.sql.
DO $$
BEGIN
    IF to_regclass('rocktalk.app_user') IS NOT NULL THEN
        GRANT INSERT ON rocktalk.app_user TO rocktalk_api;
    END IF;
    IF to_regclass('rocktalk.report') IS NOT NULL THEN
        GRANT INSERT, UPDATE ON rocktalk.report TO rocktalk_api;
    END IF;
END
$$;
