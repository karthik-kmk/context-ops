\set ON_ERROR_STOP on
\set VERBOSITY terse
\getenv admin_password PGPASSWORD
\getenv migrator_password CONTEXTOPS_MIGRATOR_PASSWORD
\getenv app_password CONTEXTOPS_APP_PASSWORD
\getenv worker_password CONTEXTOPS_WORKER_PASSWORD
\getenv maintenance_password CONTEXTOPS_MAINTENANCE_PASSWORD
\getenv dispatcher_password CONTEXTOPS_DISPATCHER_PASSWORD
\getenv checkpoint_password CONTEXTOPS_CHECKPOINTER_PASSWORD
\getenv mcp_password CONTEXTOPS_MCP_PASSWORD
\if :{?dispatcher_password}
\else
\set dispatcher_password ''
\endif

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

INSERT INTO provision_credentials
SELECT 'contextops_dispatcher', :'dispatcher_password' WHERE :'dispatcher_password' <> '';
\if :{?checkpoint_password}
INSERT INTO provision_credentials
SELECT 'contextops_checkpointer', :'checkpoint_password' WHERE :'checkpoint_password' <> '';
\endif
\if :{?mcp_password}
INSERT INTO provision_credentials
SELECT 'contextops_mcp', :'mcp_password' WHERE :'mcp_password' <> '';
\endif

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
DECLARE
    function_owner NAME;
    function_owners CONSTANT NAME[] := ARRAY[
        'contextops_identity_definer', 'contextops_job_definer', 'contextops_retention_definer',
        'contextops_lifecycle_definer', 'contextops_audit_reader'
    ]::name[];
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_auth_members AS membership
        JOIN pg_roles AS role ON role.oid = membership.member
        JOIN pg_roles AS granted_role ON granted_role.oid = membership.roleid
        WHERE (
            (role.rolname IN (SELECT role_name FROM provision_credentials)
             OR role.rolname IN ('contextops_dispatcher','contextops_mcp','contextops_checkpointer'))
            AND NOT (role.rolname = 'contextops_migrator' AND granted_role.rolname = ANY(function_owners)
                     AND NOT membership.inherit_option AND NOT membership.admin_option AND membership.set_option)
        ) OR role.rolname = ANY(function_owners)
          OR (granted_role.rolname = ANY(function_owners) AND role.rolname <> 'contextops_migrator')
    ) THEN
        RAISE EXCEPTION 'A provisioned role already has memberships. Review them before provisioning.';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'contextops_dispatcher') THEN
        CREATE ROLE contextops_dispatcher NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'contextops_mcp') THEN
        CREATE ROLE contextops_mcp NOLOGIN NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'contextops_checkpointer') THEN
        CREATE ROLE contextops_checkpointer NOLOGIN NOINHERIT;
    END IF;
    ALTER ROLE contextops_checkpointer NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB NOREPLICATION NOINHERIT;
    ALTER ROLE contextops_mcp NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB NOREPLICATION NOINHERIT;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'contextops_dispatcher'
        AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication OR rolinherit)) THEN
        ALTER ROLE contextops_dispatcher NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB NOREPLICATION NOINHERIT;
    END IF;

    FOREACH function_owner IN ARRAY function_owners LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = function_owner) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT', function_owner);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = function_owner
            AND (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)) THEN
            RAISE EXCEPTION 'A function owner has unexpected role capabilities';
        END IF;
    END LOOP;
END $$;

SELECT format('CREATE ROLE %I PASSWORD %L', credentials.role_name, credentials.password)
FROM provision_credentials AS credentials
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = credentials.role_name)
\gexec

SELECT format('ALTER ROLE %I PASSWORD %L', role_name, password)
FROM provision_credentials
WHERE role_name IN ('contextops_dispatcher','contextops_mcp','contextops_checkpointer')
    AND NOT (SELECT rolcanlogin FROM pg_roles WHERE rolname = role_name)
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
    contextops_migrator, contextops_app, contextops_worker, contextops_maintenance,
    contextops_dispatcher, contextops_mcp, contextops_checkpointer;
GRANT CREATE ON DATABASE contextops TO contextops_migrator;
GRANT contextops_identity_definer, contextops_job_definer, contextops_retention_definer,
      contextops_lifecycle_definer, contextops_audit_reader
TO contextops_migrator WITH INHERIT FALSE, SET TRUE;

-- The packaged pgvector extension is untrusted and requires a superuser.
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

-- Allow Flyway to grant only the pgvector surface needed by app and ingestion.
DO $$
DECLARE
    extension_function regprocedure;
BEGIN
    FOR extension_function IN
        SELECT dependency.objid::regprocedure
        FROM pg_catalog.pg_depend AS dependency
        JOIN pg_catalog.pg_extension AS extension ON extension.oid = dependency.refobjid
        WHERE dependency.classid = 'pg_catalog.pg_proc'::regclass
          AND dependency.refclassid = 'pg_catalog.pg_extension'::regclass
          AND dependency.deptype = 'e' AND extension.extname = 'vector'
    LOOP
        EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', extension_function);
    END LOOP;
END $$;

REVOKE USAGE ON TYPE public.vector FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO contextops_migrator WITH GRANT OPTION;
GRANT USAGE ON TYPE public.vector TO contextops_migrator WITH GRANT OPTION;
GRANT EXECUTE ON FUNCTION public.cosine_distance(public.vector, public.vector),
    public.vector(public.vector, integer, boolean), public.array_to_vector(real[], integer, boolean),
    public.vector_in(cstring, oid, integer), public.vector_out(public.vector),
    public.vector_recv(internal, oid, integer), public.vector_send(public.vector)
TO contextops_migrator WITH GRANT OPTION;
COMMIT;
