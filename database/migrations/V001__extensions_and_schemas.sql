-- pgvector is installed by the privileged local bootstrap before Flyway runs.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_extension AS extension
        JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = extension.extnamespace
        WHERE extension.extname = 'vector' AND namespace.nspname = 'public'
    ) THEN
        RAISE EXCEPTION 'pgvector must be installed in public before migration'
            USING HINT = 'Run the database provisioning step as the bootstrap administrator.';
    END IF;
END $$;

CREATE SCHEMA identity;
CREATE SCHEMA knowledge;
CREATE SCHEMA agent;
CREATE SCHEMA integrations;
CREATE SCHEMA actions;
CREATE SCHEMA infra;
CREATE SCHEMA audit;
CREATE SCHEMA checkpoints;
