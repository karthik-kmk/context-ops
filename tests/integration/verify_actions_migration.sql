\set ON_ERROR_STOP on
\set VERBOSITY terse

BEGIN;

DO $$
DECLARE
    tenant UUID;
    owner_id UUID;
    other_user UUID;
    connection UUID;
    other_connection UUID;
    action UUID;
    other_action UUID;
    version UUID := gen_random_uuid();
    other_version UUID := gen_random_uuid();
    approval UUID;
    attempt UUID;
    operation UUID := gen_random_uuid();
    payload_digest BYTEA := sha256(uuid_send(version));
    probe RECORD;
    rejected_constraint TEXT;
BEGIN
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Actions fixture', 'actions-' || gen_random_uuid()) RETURNING id INTO tenant;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (tenant, 'owner@example.invalid', 'Fixture owner', 'synthetic-fixture') RETURNING id INTO owner_id;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (tenant, 'other@example.invalid', 'Other fixture user', 'synthetic-fixture') RETURNING id INTO other_user;
    INSERT INTO integrations.connections (
        tenant_id, user_id, provider, provider_account_id, provider_email, status, granted_scopes, connected_at
    ) VALUES (tenant, owner_id, 'GMAIL', 'fixture-a', 'owner@example.invalid', 'CONNECTED', ARRAY[]::text[], now())
    RETURNING id INTO connection;
    INSERT INTO integrations.connections (
        tenant_id, user_id, provider, provider_account_id, provider_email, status, granted_scopes, connected_at
    ) VALUES (tenant, other_user, 'GMAIL', 'fixture-b', 'other@example.invalid', 'CONNECTED', ARRAY[]::text[], now())
    RETURNING id INTO other_connection;
    INSERT INTO actions.actions (
        tenant_id, user_id, connection_id, connection_version, action_type, origin, status,
        current_version_id, idempotency_key, expires_at
    ) VALUES (tenant, owner_id, connection, 1, 'CREATE_EMAIL_DRAFT', 'MANUAL', 'APPROVED',
              version, gen_random_uuid(), now() + interval '1 day') RETURNING id INTO action;
    INSERT INTO actions.actions (
        tenant_id, user_id, connection_id, connection_version, action_type, origin, status,
        current_version_id, idempotency_key, expires_at
    ) VALUES (tenant, owner_id, connection, 1, 'CREATE_EMAIL_DRAFT', 'MANUAL', 'AWAITING_APPROVAL',
              other_version, gen_random_uuid(), now() + interval '1 day') RETURNING id INTO other_action;
    INSERT INTO actions.action_versions (id, tenant_id, user_id, action_id, version_number, payload, payload_hash, created_by)
    VALUES (version, tenant, owner_id, action, 1, '{}'::jsonb, payload_digest, 'USER'),
           (other_version, tenant, owner_id, other_action, 1, '{}'::jsonb, payload_digest, 'USER');
    INSERT INTO actions.action_approvals (
        tenant_id, user_id, action_id, action_version_id, approved_by_user_id, decision, payload_hash, decided_at, valid_until
    ) VALUES (tenant, owner_id, action, version, owner_id, 'APPROVED', payload_digest,
              now(), now() + interval '1 day') RETURNING id INTO approval;
    INSERT INTO actions.action_attempts (
        tenant_id, user_id, action_id, action_version_id, approval_id, attempt_number,
        status, operation_key, rfc_message_id, started_at
    ) VALUES (tenant, owner_id, action, version, approval, 1, 'PREPARED', operation,
              '<fixture@example.invalid>', now()) RETURNING id INTO attempt;

    FOR probe IN
        SELECT * FROM (VALUES
            ('fk_actions_connection', 'UPDATE actions.actions SET connection_id = $2 WHERE id = $1'),
            ('ck_actions_status', 'UPDATE actions.actions SET status = ''INVALID'' WHERE id = $1'),
            ('ck_actions_origin', 'UPDATE actions.actions SET origin = ''AGENT'' WHERE id = $1'),
            ('ck_action_approvals_owner', 'UPDATE actions.action_approvals SET approved_by_user_id = gen_random_uuid() WHERE id = $3'),
            ('fk_action_approvals_version', 'UPDATE actions.action_approvals SET payload_hash = sha256(uuid_send(gen_random_uuid())) WHERE id = $3'),
            ('fk_action_approvals_version', 'INSERT INTO actions.action_approvals (tenant_id, user_id, action_id, action_version_id, approved_by_user_id, decision, payload_hash, decided_at, valid_until) SELECT tenant_id, user_id, action_id, $4, approved_by_user_id, decision, payload_hash, decided_at, valid_until FROM actions.action_approvals WHERE id = $3'),
            ('fk_action_attempts_approval', 'UPDATE actions.action_attempts SET approval_id = gen_random_uuid() WHERE id = $5'),
            ('fk_action_attempts_version', 'INSERT INTO actions.action_attempts (tenant_id, user_id, action_id, action_version_id, approval_id, attempt_number, status, operation_key, rfc_message_id, started_at) SELECT tenant_id, user_id, action_id, $4, approval_id, 2, ''FAILED'', operation_key, rfc_message_id, started_at FROM actions.action_attempts WHERE id = $5'),
            ('ck_action_attempts_status', 'UPDATE actions.action_attempts SET status = ''INVALID'' WHERE id = $5'),
            ('uq_action_attempts_active', 'INSERT INTO actions.action_attempts (tenant_id, user_id, action_id, action_version_id, approval_id, attempt_number, status, operation_key, rfc_message_id, started_at) SELECT tenant_id, user_id, action_id, action_version_id, approval_id, 2, ''DISPATCHING'', operation_key, rfc_message_id, started_at FROM actions.action_attempts WHERE id = $5')
        ) AS cases (constraint_name, statement)
    LOOP
        BEGIN
            EXECUTE probe.statement USING action, other_connection, approval, other_version, attempt;
            RAISE EXCEPTION 'Expected constraint % to reject the probe', probe.constraint_name;
        EXCEPTION WHEN integrity_constraint_violation THEN
            GET STACKED DIAGNOSTICS rejected_constraint = CONSTRAINT_NAME;
            IF rejected_constraint IS DISTINCT FROM probe.constraint_name THEN
                RAISE EXCEPTION 'Expected constraint %, got %', probe.constraint_name, rejected_constraint;
            END IF;
        END;
    END LOOP;

    UPDATE actions.action_attempts SET status = 'FAILED' WHERE id = attempt;
    INSERT INTO actions.action_attempts (
        tenant_id, user_id, action_id, action_version_id, approval_id, attempt_number,
        status, operation_key, rfc_message_id, started_at
    ) VALUES (tenant, owner_id, action, version, approval, 2, 'PREPARED', operation,
              '<fixture@example.invalid>', now());
END $$;

ROLLBACK;
