\set ON_ERROR_STOP on
\set VERBOSITY terse

-- Committed only in the disposable Compose project so independent logins share fixtures.
BEGIN;
INSERT INTO identity.tenants (id, name, slug, status)
VALUES ('00000000-0000-0000-0000-000000000001', 'Tenant A', 'security-a', 'ACTIVE'),
       ('00000000-0000-0000-0000-000000000002', 'Tenant B', 'security-b', 'ACTIVE'),
       ('00000000-0000-0000-0000-000000000003', 'Inactive tenant', 'security-inactive', 'INACTIVE');

INSERT INTO identity.users (id, tenant_id, email, full_name, password_hash, role, status)
VALUES ('00000000-0000-0000-0000-000000000011', '00000000-0000-0000-0000-000000000001', 'admin@example.invalid', 'Admin A', 'synthetic-fixture', 'ADMIN', 'ACTIVE'),
       ('00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000001', 'employee@example.invalid', 'Employee A', 'synthetic-fixture', 'EMPLOYEE', 'ACTIVE'),
       ('00000000-0000-0000-0000-000000000013', '00000000-0000-0000-0000-000000000001', 'inactive@example.invalid', 'Inactive employee', 'synthetic-fixture', 'EMPLOYEE', 'INACTIVE'),
       ('00000000-0000-0000-0000-000000000014', '00000000-0000-0000-0000-000000000001', 'other@example.invalid', 'Other employee', 'synthetic-fixture', 'EMPLOYEE', 'ACTIVE'),
       ('00000000-0000-0000-0000-000000000021', '00000000-0000-0000-0000-000000000002', 'admin@example.invalid', 'Admin B', 'synthetic-fixture', 'ADMIN', 'ACTIVE'),
       ('00000000-0000-0000-0000-000000000031', '00000000-0000-0000-0000-000000000003', 'admin@example.invalid', 'Inactive admin', 'synthetic-fixture', 'ADMIN', 'ACTIVE');

INSERT INTO identity.sessions (id, tenant_id, user_id, token_hash, created_at, last_seen_at, expires_at)
VALUES ('00000000-0000-0000-0000-000000000051', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', sha256(convert_to('valid fixture', 'UTF8')), now(), now(), now() + interval '1 hour'),
       ('00000000-0000-0000-0000-000000000052', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', sha256(convert_to('idle fixture', 'UTF8')),
        now() - interval '4 hours', now() - interval '3 hours', now() + interval '1 hour'),
       ('00000000-0000-0000-0000-000000000053', '00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000021', sha256(convert_to('expired fixture', 'UTF8')),
        now() - interval '4 hours', now() - interval '3 hours', now() - interval '2 hours');
INSERT INTO integrations.oauth_states (
    tenant_id, user_id, session_id, provider, state_hash, encrypted_code_verifier, code_verifier_nonce,
    encryption_key_version, created_at, expires_at
) VALUES ('00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000021', '00000000-0000-0000-0000-000000000053', 'GMAIL', sha256(convert_to('oauth fixture', 'UTF8')),
    decode(repeat('00', 32), 'hex'), decode(repeat('00', 12), 'hex'), 1,
    now() - interval '4 hours', now() - interval '3 hours');

INSERT INTO knowledge.documents (id, tenant_id, owner_user_id, name, visibility, deleted_at)
SELECT id::uuid, tenant::uuid, owner_id::uuid, 'Fixture document', visibility, deleted_at
FROM (VALUES ('00000000-0000-0000-0000-000000000101', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000011', 'COMPANY', NULL),
       ('00000000-0000-0000-0000-000000000102', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', 'PRIVATE', NULL),
       ('00000000-0000-0000-0000-000000000103', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000011', 'PRIVATE', NULL),
       ('00000000-0000-0000-0000-000000000104', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', 'PRIVATE', now()),
       ('00000000-0000-0000-0000-000000000105', '00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000021', 'COMPANY', NULL)) AS f(id, tenant, owner_id, visibility, deleted_at);
INSERT INTO knowledge.document_versions (
    id, tenant_id, document_id, version_number, original_filename, storage_key, content_type,
    file_size_bytes, checksum, ingestion_config, status
)
SELECT id::uuid, tenant::uuid, document::uuid, version_no, 'fixture.pdf', 'security/' || id, 'application/pdf',
       100, sha256(convert_to(id, 'UTF8')), '{}'::jsonb, status
FROM (VALUES
    ('00000000-0000-0000-0000-000000000201', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000101', 1, 'READY'),
    ('00000000-0000-0000-0000-000000000202', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000102', 1, 'READY'),
    ('00000000-0000-0000-0000-000000000203', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000103', 1, 'READY'),
    ('00000000-0000-0000-0000-000000000204', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000104', 1, 'READY'),
    ('00000000-0000-0000-0000-000000000205', '00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000105', 1, 'READY'),
    ('00000000-0000-0000-0000-000000000206', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000102', 2, 'PROCESSING'),
    ('00000000-0000-0000-0000-000000000207', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000102', 3, 'READY')
) AS f(id, tenant, document, version_no, status);
UPDATE knowledge.documents AS d SET active_version_id = v.id
FROM knowledge.document_versions AS v WHERE d.id = v.document_id AND v.version_number = 1;
INSERT INTO knowledge.document_chunks (
    tenant_id, document_id, document_version_id, position, content, section_path, section_heading,
    page_references, token_count, embedding_input_token_count, content_hash, embedding
)
SELECT tenant_id, document_id, id, 0, 'fixture policy', ARRAY['Fixture'], 'Fixture policy', ARRAY[1],
    2, 3, sha256(convert_to('fixture policy', 'UTF8')), array_fill(1::real, ARRAY[384])::public.vector
FROM knowledge.document_versions;

INSERT INTO agent.conversations (id, tenant_id, user_id, title, mode, next_message_sequence)
VALUES ('00000000-0000-0000-0000-000000000310', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', 'Private conversation', 'KNOWLEDGE', 3);
INSERT INTO agent.messages (id, tenant_id, user_id, conversation_id, sequence_number, role, content, status)
VALUES ('00000000-0000-0000-0000-000000000311', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000310', 1, 'USER', 'Fixture', 'COMPLETED');
INSERT INTO agent.executions (id, tenant_id, user_id, conversation_id, input_message_id, llm_provider, llm_model, correlation_id, next_event_sequence)
VALUES ('00000000-0000-0000-0000-000000000312', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000310', '00000000-0000-0000-0000-000000000311', 'fixture', 'fixture', gen_random_uuid(), 2);
INSERT INTO agent.execution_events (tenant_id, user_id, execution_id, sequence_number, event_type, payload)
VALUES ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000312', 1, 'execution.queued', '{}'::jsonb);
INSERT INTO agent.messages (id, tenant_id, user_id, conversation_id, execution_id, sequence_number, role, content, status)
VALUES ('00000000-0000-0000-0000-000000000313', '00000000-0000-0000-0000-000000000001',
    '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000310',
    '00000000-0000-0000-0000-000000000312', 2, 'ASSISTANT', 'Fixture answer', 'COMPLETED');
INSERT INTO agent.message_citations (
    tenant_id, user_id, message_id, citation_number, document_id, document_version_id, page_references
)
VALUES ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012',
    '00000000-0000-0000-0000-000000000313', 1, '00000000-0000-0000-0000-000000000102',
    '00000000-0000-0000-0000-000000000202', ARRAY[1]),
    ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012',
    '00000000-0000-0000-0000-000000000313', 2, '00000000-0000-0000-0000-000000000103',
    '00000000-0000-0000-0000-000000000203', ARRAY[1]);

INSERT INTO integrations.connections (
    id, tenant_id, user_id, provider, provider_account_id, provider_email, status, granted_scopes, connected_at
)
VALUES ('00000000-0000-0000-0000-000000000410', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', 'GMAIL', 'security-fixture', 'employee@example.invalid', 'CONNECTED', ARRAY[]::text[], now());
INSERT INTO integrations.credentials (
    tenant_id, user_id, connection_id, encrypted_access_token, access_token_nonce, encrypted_refresh_token,
    refresh_token_nonce, access_token_expires_at, encryption_key_version
)
VALUES ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000410', decode(repeat('00', 32), 'hex'), decode(repeat('00', 12), 'hex'),
    decode(repeat('00', 32), 'hex'), decode(repeat('00', 12), 'hex'), now() + interval '1 hour', 1);
INSERT INTO integrations.mcp_execution_grants (
    jti, tenant_id, user_id, connection_id, connection_version, operation, payload_hash, issued_at, expires_at, consumed_at
) VALUES ('00000000-0000-0000-0000-000000000411', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000410', 1, 'search_emails',
    sha256(convert_to('grant fixture', 'UTF8')), now() - interval '26 hours',
    now() - interval '25 hours', now() - interval '26 hours');

INSERT INTO actions.actions (
    id, tenant_id, user_id, connection_id, connection_version, action_type, origin, status,
    current_version_id, idempotency_key, expires_at
) VALUES ('00000000-0000-0000-0000-000000000510', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000410', 1, 'CREATE_EMAIL_DRAFT', 'MANUAL', 'PROPOSED',
    '00000000-0000-0000-0000-000000000511', gen_random_uuid(), now() + interval '1 day');
INSERT INTO actions.action_versions (id, tenant_id, user_id, action_id, version_number, payload, payload_hash, created_by)
VALUES ('00000000-0000-0000-0000-000000000511', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000510', 1, '{}'::jsonb, sha256(convert_to('action fixture', 'UTF8')), 'USER');

INSERT INTO infra.jobs (id, tenant_id, owner_user_id, resource_id, job_type, queue_name, deduplication_key,
    max_attempts, available_at, correlation_id)
VALUES ('00000000-0000-0000-0000-000000000610', '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', '00000000-0000-0000-0000-000000000312', 'AGENT_EXECUTION', 'interactive',
    'security:agent', 2, now(), gen_random_uuid());
INSERT INTO infra.jobs (id, job_type, queue_name, deduplication_key, max_attempts, available_at, correlation_id)
VALUES ('00000000-0000-0000-0000-000000000611', 'SYSTEM_MAINTENANCE', 'maintenance', 'security:global', 2, now(), gen_random_uuid());
INSERT INTO audit.events (tenant_id, actor_user_id, actor_type, event_type, resource_type, outcome, metadata, correlation_id)
VALUES ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', 'USER', 'fixture.created', 'job', 'SUCCESS', '{}'::jsonb, gen_random_uuid()),
       ('00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000021', 'USER', 'fixture.created', 'job', 'SUCCESS', '{}'::jsonb, gen_random_uuid());

COMMIT;
