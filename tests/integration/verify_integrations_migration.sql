\set ON_ERROR_STOP on
\set VERBOSITY terse

BEGIN;

DO $$
DECLARE
    tenant UUID;
    other_tenant UUID;
    owner_id UUID;
    other_user UUID;
    connection UUID;
    session UUID;
    grant_id UUID := gen_random_uuid();
    nonce BYTEA := decode(repeat('00', 12), 'hex');
    synthetic_ciphertext BYTEA := decode(repeat('00', 32), 'hex');
    probe RECORD;
    rejected_constraint TEXT;
BEGIN
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Integrations fixture', 'integrations-' || gen_random_uuid()) RETURNING id INTO tenant;
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Other fixture', 'integrations-' || gen_random_uuid()) RETURNING id INTO other_tenant;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (tenant, 'owner@example.invalid', 'Fixture owner', 'synthetic-fixture') RETURNING id INTO owner_id;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (tenant, 'other@example.invalid', 'Other fixture user', 'synthetic-fixture') RETURNING id INTO other_user;
    INSERT INTO identity.sessions (tenant_id, user_id, token_hash, last_seen_at, expires_at)
    VALUES (tenant, owner_id, sha256(uuid_send(owner_id)), now(), now() + interval '1 day')
    RETURNING id INTO session;
    INSERT INTO integrations.connections (
        tenant_id, user_id, provider, provider_account_id, provider_email, status, granted_scopes, connected_at
    ) VALUES (
        tenant, owner_id, 'GMAIL', 'fixture-account', 'owner@example.invalid', 'CONNECTED', ARRAY[]::text[], now()
    ) RETURNING id INTO connection;
    INSERT INTO integrations.credentials (
        tenant_id, user_id, connection_id, encrypted_access_token, access_token_nonce, encrypted_refresh_token,
        refresh_token_nonce, access_token_expires_at, encryption_key_version
    ) VALUES (tenant, owner_id, connection, synthetic_ciphertext, nonce, synthetic_ciphertext,
              nonce, now() + interval '1 hour', 1);
    INSERT INTO integrations.oauth_states (
        tenant_id, user_id, session_id, provider, state_hash, encrypted_code_verifier, code_verifier_nonce,
        encryption_key_version, expires_at
    ) VALUES (tenant, owner_id, session, 'GMAIL', sha256(uuid_send(connection)),
              synthetic_ciphertext, nonce, 1, now() + interval '10 minutes');
    INSERT INTO integrations.mcp_execution_grants (
        jti, tenant_id, user_id, connection_id, connection_version, operation,
        payload_hash, issued_at, expires_at, consumed_at
    ) VALUES (grant_id, tenant, owner_id, connection, 1, 'search_emails', sha256(uuid_send(grant_id)),
              now(), now() + interval '60 seconds', now());

    FOR probe IN
        SELECT * FROM (VALUES
            ('uq_connections_tenant_user_provider', 'INSERT INTO integrations.connections (tenant_id, user_id, provider, provider_account_id, provider_email, status, granted_scopes, connected_at) SELECT tenant_id, user_id, provider, provider_account_id, provider_email, status, granted_scopes, connected_at FROM integrations.connections WHERE id = $1'),
            ('ck_connections_status', 'UPDATE integrations.connections SET status = ''INVALID'' WHERE id = $1'),
            ('fk_credentials_connection', 'UPDATE integrations.credentials SET tenant_id = $2 WHERE connection_id = $1'),
            ('fk_credentials_connection', 'UPDATE integrations.credentials SET user_id = $3 WHERE connection_id = $1'),
            ('ck_credentials_access_token_encoding', 'UPDATE integrations.credentials SET access_token_nonce = decode(''00'', ''hex'') WHERE connection_id = $1'),
            ('fk_oauth_states_session', 'UPDATE integrations.oauth_states SET user_id = $3 WHERE session_id = $4'),
            ('ck_oauth_states_expiry', 'UPDATE integrations.oauth_states SET expires_at = created_at WHERE session_id = $4'),
            ('fk_mcp_execution_grants_connection', 'UPDATE integrations.mcp_execution_grants SET connection_id = gen_random_uuid() WHERE jti = $5'),
            ('pk_mcp_execution_grants', 'INSERT INTO integrations.mcp_execution_grants SELECT * FROM integrations.mcp_execution_grants WHERE jti = $5')
        ) AS cases (constraint_name, statement)
    LOOP
        BEGIN
            EXECUTE probe.statement USING connection, other_tenant, other_user, session, grant_id;
            RAISE EXCEPTION 'Expected constraint % to reject the probe', probe.constraint_name;
        EXCEPTION WHEN integrity_constraint_violation THEN
            GET STACKED DIAGNOSTICS rejected_constraint = CONSTRAINT_NAME;
            IF rejected_constraint IS DISTINCT FROM probe.constraint_name THEN
                RAISE EXCEPTION 'Expected constraint %, got %', probe.constraint_name, rejected_constraint;
            END IF;
        END;
    END LOOP;
END $$;

ROLLBACK;
