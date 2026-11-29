\set ON_ERROR_STOP on
\set VERBOSITY terse
\getenv admin_password PGPASSWORD
\getenv migrator_password CONTEXTOPS_MIGRATOR_PASSWORD
\getenv app_password CONTEXTOPS_APP_PASSWORD
\getenv worker_password CONTEXTOPS_WORKER_PASSWORD
\getenv maintenance_password CONTEXTOPS_MAINTENANCE_PASSWORD

BEGIN;
-- Keep password-bearing statements out of PostgreSQL's standard statement logs.
SET LOCAL log_statement = 'none';
SET LOCAL log_min_duration_statement = -1;
SET LOCAL log_min_duration_sample = -1;
SET LOCAL log_transaction_sample_rate = 0;
SET LOCAL log_min_error_statement = 'panic';
SET LOCAL log_error_verbosity = 'terse';
SET LOCAL password_encryption = 'scram-sha-256';

CREATE TEMP TABLE provision_credentials (
    role_name name PRIMARY KEY,
    password text NOT NULL CHECK (password <> '' AND password NOT LIKE 'replace-with-%')
) ON COMMIT DROP;

INSERT INTO provision_credentials VALUES
    ('contextops_migrator', :'migrator_password'),
    ('contextops_app', :'app_password'),
    ('contextops_worker', :'worker_password'),
    ('contextops_maintenance', :'maintenance_password');

SELECT count(DISTINCT password) = count(*) AND bool_and(password <> :'admin_password')
    AS distinct_passwords
FROM provision_credentials
\gset
\if :distinct_passwords
\else
    DO $$ BEGIN RAISE EXCEPTION 'Database roles require distinct local passwords'; END $$;
\endif

-- Serialize bootstrap runs against this database without holding locks after exit.
SELECT pg_advisory_xact_lock(1129270868, 1) AS provision_lock
\gset

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_auth_members AS membership
        JOIN pg_roles AS role ON role.oid = membership.member
        JOIN provision_credentials AS credentials ON credentials.role_name = role.rolname
    ) THEN
        RAISE EXCEPTION 'A provisioned role already has memberships. Review them before provisioning.';
    END IF;
END $$;

SELECT format('CREATE ROLE %I PASSWORD %L', credentials.role_name, credentials.password)
FROM provision_credentials AS credentials
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = credentials.role_name)
\gexec

SELECT format(
    'ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS',
    role_name
)
FROM provision_credentials
\gexec

REVOKE ALL ON DATABASE contextops FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE contextops TO
    contextops_migrator, contextops_app, contextops_worker, contextops_maintenance;
GRANT CREATE ON DATABASE contextops TO contextops_migrator;

-- The packaged pgvector extension is untrusted and requires a superuser.
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
GRANT USAGE ON SCHEMA public TO contextops_migrator;
COMMIT;
