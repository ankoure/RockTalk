-- 017: the project is RockTalk now, so its schema and the API's read-only
-- role follow: schema ngmdb -> rocktalk, role ngmdb_api -> rocktalk_api.
--
-- Renames keep every table, view, extension (pg_trgm lives in this schema),
-- grant and default privilege, and the role's SCRAM password. Nothing in the
-- database names the schema in a function body, so nothing else changes.
--
-- What does change is every client's CONNECTION_STRING: the role name, and
-- options=-csearch_path%3Drocktalk,public in place of ngmdb. A client still
-- on the old string can't log in, or finds no tables. So apply Terraform
-- first (it only rewrites the Parameter Store value), then run this, then
-- redeploy the API right away to pick up the new .env (docs/deploy.md), and
-- update the admin .env the scripts use.

BEGIN;
ALTER SCHEMA ngmdb RENAME TO rocktalk;
ALTER ROLE ngmdb_api RENAME TO rocktalk_api;
ALTER ROLE rocktalk_api SET search_path = rocktalk, public;
COMMIT;
