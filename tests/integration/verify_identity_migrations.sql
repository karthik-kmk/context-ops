\set ON_ERROR_STOP on
\set VERBOSITY terse

BEGIN;

DO $$
DECLARE
    first_tenant UUID;
    second_tenant UUID;
    first_user UUID;
    probe RECORD;
    rejected_constraint TEXT;
BEGIN
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Migration test A', 'migration-test-a-' || gen_random_uuid())
    RETURNING id INTO first_tenant;

    INSERT INTO identity.tenants (name, slug)
    VALUES ('Migration test B', 'migration-test-b-' || gen_random_uuid())
    RETURNING id INTO second_tenant;

    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (first_tenant, 'fixture@example.invalid', 'Migration fixture', 'synthetic-fixture')
    RETURNING id INTO first_user;

    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (second_tenant, 'fixture@example.invalid', 'Migration fixture', 'synthetic-fixture');

    INSERT INTO identity.sessions (tenant_id, user_id, token_hash, last_seen_at, expires_at)
    VALUES (first_tenant, first_user, sha256(uuid_send(first_user)), now(), now() + interval '1 hour');

    FOR probe IN
        SELECT * FROM (VALUES
            ('uq_tenants_slug', 'INSERT INTO identity.tenants (name, slug) SELECT name, slug FROM identity.tenants WHERE id = $1'),
            ('ck_tenants_status', 'UPDATE identity.tenants SET status = ''UNKNOWN'' WHERE id = $1'),
            ('uq_users_tenant_email', 'INSERT INTO identity.users (tenant_id, email, full_name, password_hash) SELECT tenant_id, email, full_name, password_hash FROM identity.users WHERE id = $3'),
            ('ck_users_email_normalized', 'UPDATE identity.users SET email = '' Fixture@example.invalid'' WHERE id = $3'),
            ('ck_users_role', 'UPDATE identity.users SET role = ''OWNER'' WHERE id = $3'),
            ('ck_users_status', 'UPDATE identity.users SET status = ''UNKNOWN'' WHERE id = $3'),
            ('fk_users_tenant', 'UPDATE identity.users SET tenant_id = gen_random_uuid() WHERE tenant_id = $2'),
            ('fk_sessions_user', 'UPDATE identity.sessions SET tenant_id = $2 WHERE user_id = $3'),
            ('uq_sessions_token_hash', 'INSERT INTO identity.sessions (tenant_id, user_id, token_hash, last_seen_at, expires_at) SELECT tenant_id, user_id, token_hash, last_seen_at, expires_at FROM identity.sessions WHERE user_id = $3'),
            ('ck_sessions_token_hash_length', 'UPDATE identity.sessions SET token_hash = decode(''00'', ''hex'') WHERE user_id = $3'),
            ('ck_sessions_expires_at', 'UPDATE identity.sessions SET expires_at = created_at WHERE user_id = $3')
        ) AS cases (constraint_name, statement)
    LOOP
        BEGIN
            EXECUTE probe.statement USING first_tenant, second_tenant, first_user;
            RAISE EXCEPTION 'Expected constraint % to reject the probe', probe.constraint_name;
        EXCEPTION WHEN integrity_constraint_violation THEN
            GET STACKED DIAGNOSTICS rejected_constraint = CONSTRAINT_NAME;
            IF rejected_constraint <> probe.constraint_name THEN
                RAISE EXCEPTION 'Expected constraint %, got %', probe.constraint_name, rejected_constraint;
            END IF;
        END;
    END LOOP;
END $$;

ROLLBACK;
