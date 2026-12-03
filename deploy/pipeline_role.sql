-- Login role for the pipeline: scripts on a workstation, batch runner jobs
-- and agent sessions (docs/deploy.md, "Pipeline role"). It owns the rocktalk
-- schema and everything in it, so it reads, writes and runs migrations
-- there. It also creates schemas: rocktalk/publish/publish_release.py puts each data
-- release in a schema of its own, release_<id> (#192), and drops old ones.
-- It isn't a superuser: it can't create roles or extensions, change server
-- settings, or alter anything outside the schemas it owns. postgres stays
-- the admin for those.
--
-- Run it as postgres after deploy/api_role.sql, then give the role a password
-- (docs/deploy.md has the steps):
--
--   psql "$ADMIN_CONNECTION_STRING" -v ON_ERROR_STOP=1 -f deploy/pipeline_role.sql
--
-- Safe to re-run. Each ALTER ... OWNER takes a brief exclusive lock on its
-- table, so run it while no job is writing.

DO $$
DECLARE
    obj record;
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rocktalk_pipeline') THEN
        CREATE ROLE rocktalk_pipeline LOGIN;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO rocktalk_pipeline', current_database());
    -- Data releases: CREATE SCHEMA release_<id> (publish_release.py).
    EXECUTE format('GRANT CREATE ON DATABASE %I TO rocktalk_pipeline', current_database());

    ALTER SCHEMA rocktalk OWNER TO rocktalk_pipeline;

    -- Tables, views and the rest move to the role; extension members don't
    -- (pg_trgm's functions live in this schema and stay with postgres), and
    -- a sequence owned by a column moves with its table.
    FOR obj IN
        SELECT c.oid::regclass AS name,
               CASE c.relkind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW'
                              WHEN 'S' THEN 'SEQUENCE' WHEN 'f' THEN 'FOREIGN TABLE'
                              ELSE 'TABLE' END AS kind
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'rocktalk'
           AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
           AND c.relowner <> 'rocktalk_pipeline'::regrole
           AND NOT EXISTS (SELECT FROM pg_depend d
                            WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                              AND (d.deptype = 'e' OR (c.relkind = 'S' AND d.deptype IN ('a', 'i'))))
    LOOP
        EXECUTE format('ALTER %s %s OWNER TO rocktalk_pipeline', obj.kind, obj.name);
    END LOOP;

    FOR obj IN
        SELECT p.oid::regprocedure AS name,
               CASE p.prokind WHEN 'p' THEN 'PROCEDURE' WHEN 'a' THEN 'AGGREGATE'
                              ELSE 'FUNCTION' END AS kind
          FROM pg_proc p
          JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname = 'rocktalk'
           AND p.proowner <> 'rocktalk_pipeline'::regrole
           AND NOT EXISTS (SELECT FROM pg_depend d
                            WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid
                              AND d.deptype = 'e')
    LOOP
        EXECUTE format('ALTER %s %s OWNER TO rocktalk_pipeline', obj.kind, obj.name);
    END LOOP;

    -- Migrations run as this role from now on, so the API's read-only role
    -- needs default privileges on what this role creates, not just postgres.
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'rocktalk_api') THEN
        ALTER DEFAULT PRIVILEGES FOR ROLE rocktalk_pipeline IN SCHEMA rocktalk
            GRANT SELECT ON TABLES TO rocktalk_api;
    END IF;
    -- Anything the admin still creates here is the pipeline's to use.
    EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA rocktalk '
                   'GRANT ALL ON TABLES TO rocktalk_pipeline', current_user);
END
$$;

ALTER ROLE rocktalk_pipeline SET search_path = rocktalk, public;
-- PostGIS and uuid-ossp live in public.
GRANT USAGE ON SCHEMA public TO rocktalk_pipeline;
