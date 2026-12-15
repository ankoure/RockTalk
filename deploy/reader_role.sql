-- Read-only logins for people outside the project (docs/deploy.md,
-- "Database roles"). rocktalk_reader is a group role that can't log in. It
-- reads the rocktalk schema and every data release's schema, apart from the
-- tables about RockTalk's own users: api_key, app_user and report.
-- A person gets a login role of their own that is a member of it, so one
-- person's access can be dropped or its password changed without touching
-- anyone else's.
--
-- Run it as postgres, once per person, then give the login a password:
--
--   psql "$ADMIN_CONNECTION_STRING" -v ON_ERROR_STOP=1 -v login=some_name -f deploy/reader_role.sql
--   psql "$ADMIN_CONNECTION_STRING" -c '\password some_name'
--
-- Their address also has to be on the Crunchy Bridge firewall, and they
-- connect by the public p. host (docs/deploy.md, "Database network").
--
-- Safe to re-run, and re-running is how the group picks up a table that a
-- later migration adds to rocktalk: there are no default privileges here, so
-- a new table about users isn't readable until someone decides it should be.
-- rocktalk/publish/publish_release.py grants the group each new release.
--
-- To take a login away: DROP ROLE some_name;

\if :{?login}
\else
    \echo 'Set the login to create: -v login=some_name'
    \quit
\endif

DO $$
DECLARE
    s text;
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rocktalk_reader') THEN
        CREATE ROLE rocktalk_reader NOLOGIN;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO rocktalk_reader', current_database());

    -- The data releases that exist now.
    FOR s IN SELECT nspname FROM pg_namespace WHERE nspname ~ '^release_[0-9_]+$'
    LOOP
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO rocktalk_reader', s);
        EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO rocktalk_reader', s);
    END LOOP;
END
$$;

GRANT USAGE ON SCHEMA rocktalk TO rocktalk_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA rocktalk TO rocktalk_reader;
-- RockTalk's own users: key hashes, emails, and what they asked for.
REVOKE ALL ON rocktalk.api_key, rocktalk.app_user, rocktalk.report FROM rocktalk_reader;
-- PostGIS lives in public.
GRANT USAGE ON SCHEMA public TO rocktalk_reader;

SELECT format('CREATE ROLE %I LOGIN', :'login')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'login') \gexec

SELECT format('GRANT rocktalk_reader TO %I', :'login') \gexec
-- Role settings aren't inherited from the group, so each login gets its own.
-- Every transaction is read-only, a runaway query is cancelled instead of
-- holding a connection on the shared database, and a few connections are
-- enough for one person.
SELECT format('ALTER ROLE %I SET default_transaction_read_only = on', :'login') \gexec
SELECT format('ALTER ROLE %I SET statement_timeout = %L', :'login', '5min') \gexec
SELECT format('ALTER ROLE %I SET search_path = rocktalk, public', :'login') \gexec
SELECT format('ALTER ROLE %I CONNECTION LIMIT 5', :'login') \gexec
