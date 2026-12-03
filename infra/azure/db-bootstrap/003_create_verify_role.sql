-- Noetva read-only database verification role (CDD-095 section 13.2, F-01).
--
-- Run by the ADMIN authority, after 001_create_roles_and_grants.sql, ONLY
-- under a separately granted DB-class authorization (CDD-095 section 18,
-- I1-RT RT-4). Creating this role in any Azure database is NOT authorized by
-- the source change that adds this file.
--
-- Security boundary = the grant set below, nothing else:
--   * zero role memberships (NOINHERIT is therefore inert, and pg_read_all_data /
--     pg_read_all_stats / pg_monitor are deliberately NOT granted);
--   * SELECT only, on schema public's tables, now and for future tables
--     created by noetva_migrate (the owner of every migrated object);
--   * no TEMP / CREATE: 001 already revoked ALL on database ctec and schema
--     public from PUBLIC, and nothing here grants them back.
-- default_transaction_read_only below is HYGIENE ONLY. The role can SET it
-- off for its own session; the V3 Docker proof shows writes are still denied
-- by the grant set when it does.
--
-- The password is supplied as a psql variable (`-v verify_password=...`) and
-- is never echoed. Idempotent.

\set ON_ERROR_STOP on

DO $do$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'noetva_verify') THEN
        CREATE ROLE noetva_verify LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
            NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 2;
    END IF;
END
$do$;

ALTER ROLE noetva_verify WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
    NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 2;
ALTER ROLE noetva_verify WITH PASSWORD :'verify_password';

GRANT CONNECT ON DATABASE ctec TO noetva_verify;
GRANT USAGE ON SCHEMA public TO noetva_verify;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO noetva_verify;
ALTER DEFAULT PRIVILEGES FOR ROLE noetva_migrate IN SCHEMA public
    GRANT SELECT ON TABLES TO noetva_verify;

ALTER ROLE noetva_verify SET default_transaction_read_only = on;
ALTER ROLE noetva_verify SET statement_timeout = '10min';

SELECT 'verify role ready: noetva_verify (SELECT-only, no memberships)' AS result;
