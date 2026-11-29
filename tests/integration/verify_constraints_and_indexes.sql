\set ON_ERROR_STOP on
\set VERBOSITY terse

BEGIN;

DO $$
DECLARE
    tenant_a UUID;
    tenant_b UUID;
    user_a UUID;
    user_b UUID;
    document_a UUID;
    other_document UUID;
    version_a UUID;
    other_version UUID;
    conversation_a UUID;
    other_conversation UUID;
    input_message UUID;
    other_input UUID;
    execution_a UUID;
    other_execution UUID;
    connection_a UUID;
    connection_b UUID;
    action_a UUID;
    other_action UUID;
    action_version UUID := gen_random_uuid();
    other_action_version UUID := gen_random_uuid();
    grant_a UUID := gen_random_uuid();
    probe RECORD;
    rejected_constraint TEXT;
BEGIN
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Constraint fixture A', 'constraints-' || gen_random_uuid()) RETURNING id INTO tenant_a;
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Constraint fixture B', 'constraints-' || gen_random_uuid()) RETURNING id INTO tenant_b;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (tenant_a, 'a@example.invalid', 'Fixture A', 'synthetic-fixture') RETURNING id INTO user_a;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (tenant_b, 'b@example.invalid', 'Fixture B', 'synthetic-fixture') RETURNING id INTO user_b;

    INSERT INTO knowledge.documents (tenant_id, owner_user_id, name, visibility)
    VALUES (tenant_a, user_a, 'Document A', 'PRIVATE') RETURNING id INTO document_a;
    INSERT INTO knowledge.documents (tenant_id, owner_user_id, name, visibility)
    VALUES (tenant_a, user_a, 'Other document', 'PRIVATE') RETURNING id INTO other_document;
    INSERT INTO knowledge.document_versions (
        tenant_id, document_id, version_number, original_filename, storage_key,
        content_type, file_size_bytes, checksum, ingestion_config, status
    ) VALUES (tenant_a, document_a, 1, 'fixture.pdf', 'constraint/' || document_a, 'application/pdf',
        256, sha256(uuid_send(document_a)), '{}'::jsonb, 'READY') RETURNING id INTO version_a;
    INSERT INTO knowledge.document_versions (
        tenant_id, document_id, version_number, original_filename, storage_key,
        content_type, file_size_bytes, checksum, ingestion_config, status
    ) VALUES (tenant_a, other_document, 1, 'fixture.pdf', 'constraint/' || other_document,
        'application/pdf', 256, sha256(uuid_send(other_document)), '{}'::jsonb, 'READY')
    RETURNING id INTO other_version;
    UPDATE knowledge.documents SET active_version_id = version_a WHERE id = document_a;

    INSERT INTO agent.conversations (tenant_id, user_id, title, mode)
    VALUES (tenant_a, user_a, 'Conversation A', 'AGENT') RETURNING id INTO conversation_a;
    INSERT INTO agent.conversations (tenant_id, user_id, title, mode)
    VALUES (tenant_a, user_a, 'Other conversation', 'AGENT') RETURNING id INTO other_conversation;
    INSERT INTO agent.messages (tenant_id, user_id, conversation_id, sequence_number, role, content, status)
    VALUES (tenant_a, user_a, conversation_a, 1, 'USER', 'Fixture', 'COMPLETED') RETURNING id INTO input_message;
    INSERT INTO agent.messages (tenant_id, user_id, conversation_id, sequence_number, role, content, status)
    VALUES (tenant_a, user_a, other_conversation, 1, 'USER', 'Fixture', 'COMPLETED') RETURNING id INTO other_input;
    INSERT INTO agent.executions (tenant_id, user_id, conversation_id, input_message_id, llm_provider, llm_model, correlation_id)
    VALUES (tenant_a, user_a, conversation_a, input_message, 'fixture', 'fixture', gen_random_uuid())
    RETURNING id INTO execution_a;
    INSERT INTO agent.executions (tenant_id, user_id, conversation_id, input_message_id, llm_provider, llm_model, correlation_id)
    VALUES (tenant_a, user_a, other_conversation, other_input, 'fixture', 'fixture', gen_random_uuid())
    RETURNING id INTO other_execution;
    UPDATE agent.messages SET execution_id = execution_a WHERE id = input_message;

    INSERT INTO integrations.connections (
        tenant_id, user_id, provider, provider_account_id, provider_email, status, granted_scopes, connected_at
    ) VALUES (tenant_a, user_a, 'GMAIL', 'fixture-a', 'a@example.invalid', 'CONNECTED', ARRAY[]::text[], now())
    RETURNING id INTO connection_a;
    INSERT INTO integrations.connections (
        tenant_id, user_id, provider, provider_account_id, provider_email, status, granted_scopes, connected_at
    ) VALUES (tenant_b, user_b, 'GMAIL', 'fixture-b', 'b@example.invalid', 'CONNECTED', ARRAY[]::text[], now())
    RETURNING id INTO connection_b;
    INSERT INTO actions.actions (
        tenant_id, user_id, connection_id, connection_version, action_type, origin, status,
        current_version_id, idempotency_key, expires_at
    ) VALUES (tenant_a, user_a, connection_a, 1, 'CREATE_EMAIL_DRAFT', 'MANUAL', 'PROPOSED',
        action_version, gen_random_uuid(), now() + interval '1 day') RETURNING id INTO action_a;
    INSERT INTO actions.actions (
        tenant_id, user_id, connection_id, connection_version, action_type, origin, status,
        current_version_id, idempotency_key, expires_at
    ) VALUES (tenant_a, user_a, connection_a, 1, 'CREATE_EMAIL_DRAFT', 'MANUAL', 'PROPOSED',
        other_action_version, gen_random_uuid(), now() + interval '1 day') RETURNING id INTO other_action;
    INSERT INTO actions.action_versions (id, tenant_id, user_id, action_id, version_number, payload, payload_hash, created_by)
    VALUES (action_version, tenant_a, user_a, action_a, 1, '{}'::jsonb, sha256(uuid_send(action_version)), 'USER'),
           (other_action_version, tenant_a, user_a, other_action, 1, '{}'::jsonb, sha256(uuid_send(other_action_version)), 'USER');
    SET CONSTRAINTS actions.fk_actions_current_version IMMEDIATE;

    INSERT INTO integrations.mcp_execution_grants (
        jti, tenant_id, user_id, connection_id, connection_version, operation,
        payload_hash, issued_at, expires_at, consumed_at
    ) VALUES (grant_a, tenant_a, user_a, connection_a, 1, 'search_emails',
        sha256(uuid_send(grant_a)), now(), now() + interval '1 minute', now());
    UPDATE integrations.mcp_execution_grants SET action_id = action_a WHERE jti = grant_a;

    FOR probe IN
        SELECT * FROM (VALUES
            ('fk_documents_active_version', 'UPDATE knowledge.documents SET active_version_id = $2 WHERE id = $1'),
            ('fk_documents_active_version', 'DELETE FROM knowledge.document_versions WHERE id = $3'),
            ('fk_messages_execution', 'UPDATE agent.messages SET execution_id = $5 WHERE id = $4'),
            ('fk_messages_execution', 'DELETE FROM agent.executions WHERE id = $6'),
            ('fk_actions_current_version', 'UPDATE actions.actions SET current_version_id = $8 WHERE id = $7'),
            ('fk_actions_current_version', 'DELETE FROM actions.action_versions WHERE id = $9'),
            ('fk_mcp_execution_grants_action', 'UPDATE integrations.mcp_execution_grants SET tenant_id = $11, user_id = $12, connection_id = $13 WHERE jti = $10')
        ) AS cases (constraint_name, statement)
    LOOP
        BEGIN
            SET CONSTRAINTS actions.fk_actions_current_version DEFERRED;
            EXECUTE probe.statement USING document_a, other_version, version_a, input_message,
                other_execution, execution_a, action_a, other_action_version, action_version,
                grant_a, tenant_b, user_b, connection_b;
            SET CONSTRAINTS actions.fk_actions_current_version IMMEDIATE;
            RAISE EXCEPTION 'Expected constraint % to reject the probe', probe.constraint_name;
        EXCEPTION WHEN foreign_key_violation THEN
            GET STACKED DIAGNOSTICS rejected_constraint = CONSTRAINT_NAME;
            IF rejected_constraint IS DISTINCT FROM probe.constraint_name THEN
                RAISE EXCEPTION 'Expected constraint %, got %', probe.constraint_name, rejected_constraint;
            END IF;
        END;
    END LOOP;

    UPDATE knowledge.documents SET active_version_id = NULL WHERE id = document_a;
    DELETE FROM knowledge.document_versions WHERE id = version_a;
    UPDATE agent.messages SET execution_id = NULL WHERE id = input_message;
    DELETE FROM agent.executions WHERE id = execution_a;
    UPDATE integrations.mcp_execution_grants SET action_id = NULL WHERE jti = grant_a;
    SET CONSTRAINTS actions.fk_actions_current_version DEFERRED;
    DELETE FROM actions.action_versions WHERE id = action_version;
    DELETE FROM actions.actions WHERE id = action_a;
    SET CONSTRAINTS ALL IMMEDIATE;
END $$;

DO $$
DECLARE
    expected RECORD;
    actual RECORD;
BEGIN
    FOR expected IN
        SELECT * FROM (VALUES
            ('identity.idx_users_tenant_created', 'btree', ARRAY['tenant_id', 'created_at DESC', 'id DESC'], NULL::text),
            ('knowledge.idx_documents_tenant_created', 'btree', ARRAY['tenant_id', 'created_at DESC', 'id DESC'], '(deleted_at IS NULL)'),
            ('knowledge.idx_document_chunks_search_vector', 'gin', ARRAY['search_vector'], NULL),
            ('agent.idx_conversations_tenant_user_updated', 'btree', ARRAY['tenant_id', 'user_id', 'updated_at DESC', 'id DESC'], '(deleted_at IS NULL)'),
            ('integrations.idx_mcp_execution_grants_connection_consumed', 'btree', ARRAY['connection_id', 'consumed_at'], NULL),
            ('integrations.idx_mcp_execution_grants_action', 'btree', ARRAY['action_id'], '(action_id IS NOT NULL)'),
            ('actions.idx_actions_tenant_user_created', 'btree', ARRAY['tenant_id', 'user_id', 'created_at DESC', 'id DESC'], NULL),
            ('infra.idx_jobs_running_lease', 'btree', ARRAY['lease_expires_at'], '((status)::text = ''RUNNING''::text)'),
            ('infra.idx_outbox_events_pending_available', 'btree', ARRAY['available_at', 'created_at'], '((status)::text = ''PENDING''::text)'),
            ('infra.idx_outbox_events_publishing_lease', 'btree', ARRAY['lease_expires_at'], '((status)::text = ''PUBLISHING''::text)'),
            ('audit.idx_audit_events_tenant_created', 'btree', ARRAY['tenant_id', 'created_at DESC', 'id DESC'], NULL)
        ) AS definitions (index_name, method, key_columns, predicate)
    LOOP
        SELECT am.amname, idx.indisvalid, pg_get_expr(idx.indpred, idx.indrelid) AS predicate,
               ARRAY(SELECT pg_get_indexdef(idx.indexrelid, position, false) ||
                            CASE WHEN (idx.indoption[position - 1] & 1) = 1 THEN ' DESC' ELSE '' END
                     FROM generate_series(1, idx.indnkeyatts) AS position) AS key_columns
        INTO actual
        FROM pg_index AS idx
        JOIN pg_class AS cls ON cls.oid = idx.indexrelid
        JOIN pg_am AS am ON am.oid = cls.relam
        WHERE idx.indexrelid = to_regclass(expected.index_name);

        IF NOT FOUND OR NOT actual.indisvalid OR actual.amname <> expected.method
            OR actual.key_columns IS DISTINCT FROM expected.key_columns
            OR actual.predicate IS DISTINCT FROM expected.predicate THEN
            RAISE EXCEPTION 'Index definition differs for % (found %)', expected.index_name, actual;
        END IF;
    END LOOP;
END $$;

ROLLBACK;
