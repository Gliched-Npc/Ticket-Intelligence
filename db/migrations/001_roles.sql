-- Roles. Cluster-wide; created only if missing. Passwords are set by
-- scripts/db_migrate.py from .env, never written here.
--
--   tg_owner  NOLOGIN. Owns the schema, tables, triggers and functions.
--   tg_app    intake / scan / review service. SELECT + INSERT only.
--   tg_worker later stages (OCR, chunking...). No access to raw email
--             bytes; reads part bytes only through tg.fetch_released_source().
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tg_owner') THEN
        CREATE ROLE tg_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tg_app') THEN
        CREATE ROLE tg_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tg_worker') THEN
        CREATE ROLE tg_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
END
$$;
