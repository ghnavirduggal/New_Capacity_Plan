-- =============================================================================
-- One-off bootstrap, run by a DBA / superuser (or the managed-DB admin role).
-- Creates the two roles and the database. Passwords are NOT set here: set them
-- from the secrets manager, or better, use IAM / Entra database authentication.
-- =============================================================================
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'capacity_owner') THEN
    CREATE ROLE capacity_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'capacity_app') THEN
    CREATE ROLE capacity_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT
      CONNECTION LIMIT 100;
  END IF;
END $$;

-- The migrator logs in as a separate, CI-only role that is granted capacity_owner:
--   CREATE ROLE capacity_migrator LOGIN IN ROLE capacity_owner;
-- Then: CREATE DATABASE capacity OWNER capacity_owner;
--       REVOKE ALL ON DATABASE capacity FROM PUBLIC;
--       GRANT CONNECT ON DATABASE capacity TO capacity_app;
-- Migrations run with: SET ROLE capacity_owner;
