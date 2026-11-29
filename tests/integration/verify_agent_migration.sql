\set ON_ERROR_STOP on
\set VERBOSITY terse

BEGIN;

DO $$
DECLARE
    fixture_tenant UUID;
    other_tenant UUID;
    fixture_user UUID;
    conversation UUID;
    other_conversation UUID;
    input_message UUID;
    next_message UUID;
    other_message UUID;
    assistant_message UUID;
    execution UUID;
    event_id UUID;
    document UUID;
    version UUID;
    chunk UUID;
    citation UUID;
    probe RECORD;
    rejected_constraint TEXT;
BEGIN
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Agent fixture', 'agent-' || gen_random_uuid()) RETURNING id INTO fixture_tenant;
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Other fixture', 'agent-' || gen_random_uuid()) RETURNING id INTO other_tenant;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (fixture_tenant, 'agent@example.invalid', 'Agent fixture', 'synthetic-fixture')
    RETURNING id INTO fixture_user;

    INSERT INTO agent.conversations (tenant_id, user_id, title, mode)
    VALUES (fixture_tenant, fixture_user, 'Agent fixture', 'AGENT') RETURNING id INTO conversation;
    INSERT INTO agent.conversations (tenant_id, user_id, title, mode)
    VALUES (fixture_tenant, fixture_user, 'Other fixture', 'KNOWLEDGE') RETURNING id INTO other_conversation;

    INSERT INTO agent.messages (
        tenant_id, user_id, conversation_id, sequence_number, role, content, status, client_message_id
    ) VALUES (fixture_tenant, fixture_user, conversation, 1, 'USER', 'Fixture input', 'COMPLETED', gen_random_uuid())
    RETURNING id INTO input_message;
    INSERT INTO agent.messages (tenant_id, user_id, conversation_id, sequence_number, role, content, status)
    VALUES (fixture_tenant, fixture_user, conversation, 2, 'USER', 'Next input', 'COMPLETED')
    RETURNING id INTO next_message;
    INSERT INTO agent.messages (
        tenant_id, user_id, conversation_id, sequence_number, role, content, status, client_message_id
    )
    SELECT tenant_id, user_id, other_conversation, 1, role, content, status, client_message_id
    FROM agent.messages WHERE id = input_message RETURNING id INTO other_message;

    INSERT INTO agent.executions (
        tenant_id, user_id, conversation_id, input_message_id, llm_provider, llm_model, correlation_id
    ) VALUES (fixture_tenant, fixture_user, conversation, input_message, 'fixture', 'fixture', gen_random_uuid())
    RETURNING id INTO execution;
    INSERT INTO agent.messages (
        tenant_id, user_id, conversation_id, execution_id, sequence_number, role, content, status, answer_status
    ) VALUES (fixture_tenant, fixture_user, conversation, execution, 3, 'ASSISTANT',
              'Fixture answer', 'COMPLETED', 'ANSWERED') RETURNING id INTO assistant_message;
    INSERT INTO agent.execution_events (tenant_id, user_id, execution_id, sequence_number, event_type, payload)
    VALUES (fixture_tenant, fixture_user, execution, 1, 'execution.queued', '{}'::jsonb) RETURNING id INTO event_id;

    INSERT INTO knowledge.documents (tenant_id, owner_user_id, name, visibility)
    VALUES (fixture_tenant, fixture_user, 'Source fixture', 'PRIVATE') RETURNING id INTO document;
    INSERT INTO knowledge.document_versions (
        tenant_id, document_id, version_number, original_filename, storage_key,
        content_type, file_size_bytes, checksum, ingestion_config
    ) VALUES (fixture_tenant, document, 1, 'fixture.pdf', 'agent-fixture/' || document, 'application/pdf',
              256, sha256(uuid_send(document)), '{}'::jsonb) RETURNING id INTO version;
    INSERT INTO knowledge.document_chunks (
        tenant_id, document_id, document_version_id, position, content, section_path, section_heading,
        page_references, token_count, embedding_input_token_count, content_hash, embedding
    ) VALUES (fixture_tenant, document, version, 0, 'Fixture', ARRAY['Fixture'], 'Fixture', ARRAY[1],
              1, 2, sha256(uuid_send(version)), array_fill(0::real, ARRAY[384])::public.vector)
    RETURNING id INTO chunk;
    INSERT INTO agent.message_citations (
        tenant_id, user_id, message_id, citation_number, document_id, document_version_id, chunk_id, page_references
    ) VALUES (fixture_tenant, fixture_user, assistant_message, 1, document, version, chunk, ARRAY[1])
    RETURNING id INTO citation;

    FOR probe IN
        SELECT * FROM (VALUES
            ('ck_conversations_mode', 'UPDATE agent.conversations SET mode = ''INVALID'' WHERE id = $1'),
            ('fk_conversations_user', 'INSERT INTO agent.conversations (tenant_id, user_id, title, mode) SELECT $2, user_id, title, mode FROM agent.conversations WHERE id = $3'),
            ('ck_messages_status', 'UPDATE agent.messages SET status = ''INVALID'' WHERE id = $4'),
            ('ck_messages_answer_status', 'UPDATE agent.messages SET answer_status = ''INVALID'' WHERE id = $4'),
            ('fk_messages_conversation', 'UPDATE agent.messages SET tenant_id = $2 WHERE id = $6'),
            ('uq_messages_conversation_client_id', 'UPDATE agent.messages SET client_message_id = (SELECT client_message_id FROM agent.messages WHERE id = $5) WHERE id = $6'),
            ('uq_messages_assistant_execution', 'INSERT INTO agent.messages (tenant_id, user_id, conversation_id, execution_id, sequence_number, role, content, status) SELECT tenant_id, user_id, conversation_id, execution_id, 4, role, content, status FROM agent.messages WHERE id = $4'),
            ('ck_executions_status', 'UPDATE agent.executions SET status = ''INVALID'' WHERE id = $7'),
            ('fk_executions_input_message', 'UPDATE agent.executions SET input_message_id = $8 WHERE id = $7'),
            ('uq_executions_active_conversation', 'INSERT INTO agent.executions (tenant_id, user_id, conversation_id, input_message_id, status, llm_provider, llm_model, correlation_id) SELECT tenant_id, user_id, conversation_id, $6, ''AWAITING_ACTION'', llm_provider, llm_model, gen_random_uuid() FROM agent.executions WHERE id = $7'),
            ('fk_execution_events_execution', 'UPDATE agent.execution_events SET tenant_id = $2 WHERE id = $9'),
            ('uq_execution_events_execution_sequence', 'INSERT INTO agent.execution_events (tenant_id, user_id, execution_id, sequence_number, event_type, payload) SELECT tenant_id, user_id, execution_id, sequence_number, event_type, payload FROM agent.execution_events WHERE id = $9'),
            ('fk_message_citations_message', 'UPDATE agent.message_citations SET user_id = gen_random_uuid() WHERE id = $10'),
            ('fk_message_citations_version', 'UPDATE agent.message_citations SET document_id = gen_random_uuid(), chunk_id = NULL WHERE id = $10'),
            ('fk_message_citations_chunk', 'UPDATE agent.message_citations SET chunk_id = gen_random_uuid() WHERE id = $10')
        ) AS cases (constraint_name, statement)
    LOOP
        BEGIN
            EXECUTE probe.statement USING conversation, other_tenant, other_conversation, assistant_message,
                input_message, next_message, execution, other_message, event_id, citation;
            RAISE EXCEPTION 'Expected constraint % to reject the probe', probe.constraint_name;
        EXCEPTION WHEN integrity_constraint_violation THEN
            GET STACKED DIAGNOSTICS rejected_constraint = CONSTRAINT_NAME;
            IF rejected_constraint IS DISTINCT FROM probe.constraint_name THEN
                RAISE EXCEPTION 'Expected constraint %, got %', probe.constraint_name, rejected_constraint;
            END IF;
        END;
    END LOOP;

    DELETE FROM knowledge.document_chunks WHERE id = chunk;
    IF NOT EXISTS (
        SELECT 1 FROM agent.message_citations
        WHERE id = citation AND chunk_id IS NULL AND document_id = document AND document_version_id = version
    ) THEN
        RAISE EXCEPTION 'Chunk deletion must preserve citation provenance';
    END IF;

    UPDATE agent.executions SET status = 'COMPLETED' WHERE id = execution;
    INSERT INTO agent.executions (
        tenant_id, user_id, conversation_id, input_message_id, llm_provider, llm_model, correlation_id
    ) VALUES (fixture_tenant, fixture_user, conversation, next_message, 'fixture', 'fixture', gen_random_uuid());
END $$;

ROLLBACK;
