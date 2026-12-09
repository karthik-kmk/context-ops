\set ON_ERROR_STOP on
\set VERBOSITY terse

DO $$
DECLARE
    forbidden_query text;
BEGIN
    IF identity.current_tenant_id() IS NOT NULL OR identity.current_user_id() IS NOT NULL
       OR identity.is_active_employee() OR identity.is_admin()
       OR EXISTS (SELECT 1 FROM knowledge.documents)
       OR EXISTS (SELECT 1 FROM knowledge.document_download_source('00000000-0000-0000-0000-000000000101', NULL))
       OR EXISTS (SELECT 1 FROM integrations.credentials) THEN
        RAISE EXCEPTION 'Missing context exposed data';
    END IF;
    IF (SELECT count(*) FROM identity.lookup_login_user('security-a', ' EMPLOYEE@example.invalid ')) <> 1
        OR EXISTS (SELECT 1 FROM identity.lookup_login_user('security-a', 'inactive@example.invalid'))
        OR EXISTS (SELECT 1 FROM identity.lookup_login_user('security-inactive', 'admin@example.invalid'))
        OR (SELECT count(*) FROM identity.resolve_session(sha256(convert_to('valid fixture', 'UTF8')))) <> 1
        OR EXISTS (SELECT 1 FROM identity.resolve_session(sha256(convert_to('idle fixture', 'UTF8'))))
        OR EXISTS (SELECT 1 FROM identity.resolve_session(sha256(convert_to('expired fixture', 'UTF8')))) THEN
        RAISE EXCEPTION 'Unexpected pre-authentication function results';
    END IF;
    FOREACH forbidden_query IN ARRAY ARRAY[
        'SELECT password_hash FROM identity.users', 'SELECT token_hash FROM identity.sessions',
        'SELECT * FROM checkpoints.checkpoints', 'SELECT * FROM integrations.mcp_execution_grants',
        'SELECT * FROM audit.events', 'UPDATE audit.events SET metadata = ''{}''',
        'DELETE FROM audit.events', 'CREATE SCHEMA security_probe', 'SET ROLE contextops_migrator',
        'SET ROLE contextops_identity_definer', 'SELECT identity.purge_expired_sessions()',
        'SELECT identity.bootstrap_admin(NULL,NULL,NULL,NULL,NULL)', 'SELECT infra.lookup_job_owner(NULL)'
    ] LOOP
        BEGIN
            EXECUTE forbidden_query;
            RAISE EXCEPTION 'Expected permission denial for %', forbidden_query;
        EXCEPTION WHEN insufficient_privilege THEN NULL;
        END;
    END LOOP;
END $$;

BEGIN;
DO $$
BEGIN
    PERFORM set_config('app.tenant_id', 'invalid', true);
    PERFORM set_config('app.user_id', '00000000-0000-0000-0000-000000000012', true);
    IF identity.is_active_employee() OR EXISTS (SELECT 1 FROM knowledge.document_chunks) THEN
        RAISE EXCEPTION 'Malformed tenant context did not fail closed';
    END IF;
    PERFORM set_config('app.tenant_id', '00000000-0000-0000-0000-000000000002', true);
    IF identity.is_active_employee() THEN
        RAISE EXCEPTION 'Cross-tenant context did not fail closed';
    END IF;
    PERFORM set_config('app.tenant_id', '00000000-0000-0000-0000-000000000001', true);
    PERFORM set_config('app.user_id', '00000000-0000-0000-0000-000000000013', true);
    IF identity.is_active_employee()
       OR EXISTS (SELECT 1 FROM knowledge.document_download_source('00000000-0000-0000-0000-000000000101', NULL)) THEN
        RAISE EXCEPTION 'Inactive user context did not fail closed';
    END IF;
    PERFORM set_config('app.tenant_id', '00000000-0000-0000-0000-000000000003', true);
    PERFORM set_config('app.user_id', '00000000-0000-0000-0000-000000000031', true);
    IF identity.is_active_employee() THEN
        RAISE EXCEPTION 'Inactive tenant context did not fail closed';
    END IF;
    PERFORM set_config('app.tenant_id', '00000000-0000-0000-0000-000000000001', true);
    PERFORM set_config('app.user_id', '00000000-0000-0000-0000-000000000012', true);
    IF NOT identity.is_active_employee() THEN
        RAISE EXCEPTION 'Valid context was rejected';
    END IF;
END $$;
COMMIT;
DO $$ BEGIN
    IF identity.current_user_id() IS NOT NULL THEN RAISE EXCEPTION 'Context leaked after commit'; END IF;
END $$;

BEGIN;
DO $$
DECLARE
    fixture_document uuid;
    found_documents uuid[];
BEGIN
    PERFORM set_config('app.tenant_id', '00000000-0000-0000-0000-000000000001', true);
    PERFORM set_config('app.user_id', '00000000-0000-0000-0000-000000000012', true);
    SELECT array_agg(id ORDER BY id) INTO found_documents FROM knowledge.documents;
    IF found_documents IS DISTINCT FROM ARRAY['00000000-0000-0000-0000-000000000101'::uuid, '00000000-0000-0000-0000-000000000102'::uuid] THEN
        RAISE EXCEPTION 'Employee document visibility was incorrect';
    END IF;
    IF (SELECT version_id FROM knowledge.document_download_source(
            '00000000-0000-0000-0000-000000000101', NULL))
       IS DISTINCT FROM '00000000-0000-0000-0000-000000000201'::uuid
       OR EXISTS (
           SELECT 1 FROM (VALUES
               ('00000000-0000-0000-0000-000000000103'::uuid), -- another owner's private document
               ('00000000-0000-0000-0000-000000000104'::uuid), -- caller's deleted document
               ('00000000-0000-0000-0000-000000000105'::uuid)  -- another tenant's company document
           ) AS denied(id)
           CROSS JOIN LATERAL knowledge.document_download_source(denied.id, NULL)
       )
       OR EXISTS (SELECT 1 FROM knowledge.document_download_source(
           '00000000-0000-0000-0000-000000000101', '00000000-0000-0000-0000-000000000202')) THEN
        RAISE EXCEPTION 'Download locator accepted an unauthorized document or mismatched version';
    END IF;
    SELECT array_agg(document_id ORDER BY document_id) INTO found_documents
    FROM knowledge.document_chunks WHERE search_vector @@ plainto_tsquery('english', 'policy');
    IF found_documents IS DISTINCT FROM ARRAY['00000000-0000-0000-0000-000000000101'::uuid, '00000000-0000-0000-0000-000000000102'::uuid] THEN
        RAISE EXCEPTION 'Lexical retrieval included unauthorized, inactive or stale chunks';
    END IF;
    SELECT array_agg(document_id ORDER BY document_id) INTO found_documents
    FROM (SELECT document_id FROM knowledge.document_chunks
          ORDER BY embedding OPERATOR(public.<=>) ('[' || repeat('1,', 383) || '1]')::public.vector LIMIT 20) AS candidates;
    IF found_documents IS DISTINCT FROM ARRAY['00000000-0000-0000-0000-000000000101'::uuid, '00000000-0000-0000-0000-000000000102'::uuid] THEN
        RAISE EXCEPTION 'Vector retrieval included unauthorized, inactive or stale chunks';
    END IF;
    IF (SELECT count(*) FROM agent.messages) <> 2 OR (SELECT count(*) FROM agent.execution_events) <> 1
        OR (SELECT array_agg(citation_number) FROM agent.message_citations) IS DISTINCT FROM ARRAY[1]
        OR (SELECT count(*) FROM actions.action_versions) <> 1 OR (SELECT count(*) FROM integrations.credentials) <> 1
        OR EXISTS (SELECT 1 FROM audit.sanitized_events) THEN
        RAISE EXCEPTION 'Employee-owned child data or credential visibility was incorrect';
    END IF;
    UPDATE knowledge.documents SET name = 'Authorized update' WHERE id = '00000000-0000-0000-0000-000000000101';
    IF FOUND THEN RAISE EXCEPTION 'Employee updated a company document'; END IF;
    INSERT INTO knowledge.documents (tenant_id, owner_user_id, name, visibility)
    VALUES ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', 'Disposable private document', 'PRIVATE') RETURNING id INTO fixture_document;
    UPDATE knowledge.documents SET name = 'Authorized update' WHERE id = fixture_document;
    IF NOT FOUND THEN RAISE EXCEPTION 'Employee could not update their document'; END IF;
    BEGIN
        INSERT INTO knowledge.documents (tenant_id, owner_user_id, name, visibility)
        VALUES ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000011', 'Forged owner', 'PRIVATE');
        RAISE EXCEPTION 'Ownership spoofing was accepted';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        UPDATE identity.users SET role = 'ADMIN' WHERE id = '00000000-0000-0000-0000-000000000012';
        RAISE EXCEPTION 'Employee escalated application role';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        DELETE FROM knowledge.documents WHERE id = fixture_document;
        RAISE EXCEPTION 'Direct document deletion was accepted';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    DELETE FROM identity.sessions WHERE id = '00000000-0000-0000-0000-000000000052';
    IF NOT FOUND THEN RAISE EXCEPTION 'Employee could not delete own session'; END IF;
    INSERT INTO audit.events (tenant_id, actor_user_id, actor_type, event_type, resource_type, outcome, metadata, correlation_id)
    VALUES ('00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000012', 'USER', 'fixture.appended', 'job', 'SUCCESS', '{}'::jsonb, gen_random_uuid());
    IF NOT knowledge.soft_delete_document(fixture_document)
        OR NOT agent.soft_delete_conversation('00000000-0000-0000-0000-000000000310') THEN
        RAISE EXCEPTION 'Authorized soft deletion failed';
    END IF;
    IF EXISTS (SELECT 1 FROM knowledge.documents WHERE id = fixture_document)
        OR EXISTS (SELECT 1 FROM agent.messages) OR EXISTS (SELECT 1 FROM agent.execution_events)
        OR EXISTS (SELECT 1 FROM agent.message_citations) THEN
        RAISE EXCEPTION 'Soft-deleted rows or child data remained visible';
    END IF;
END $$;
ROLLBACK;
DO $$ BEGIN
    IF identity.current_user_id() IS NOT NULL THEN RAISE EXCEPTION 'Context leaked after rollback'; END IF;
END $$;

BEGIN;
DO $$
BEGIN
    PERFORM set_config('app.tenant_id', '00000000-0000-0000-0000-000000000001', true);
    PERFORM set_config('app.user_id', '00000000-0000-0000-0000-000000000011', true);
    IF NOT identity.is_admin() OR (SELECT count(id) FROM identity.users) <> 4
        OR EXISTS (SELECT 1 FROM knowledge.document_download_source(
            '00000000-0000-0000-0000-000000000102', '00000000-0000-0000-0000-000000000202'))
        OR (SELECT count(*) FROM audit.sanitized_events) <> 1
        OR (SELECT count(*) FROM knowledge.documents) <> 2
        OR EXISTS (SELECT 1 FROM knowledge.document_chunks WHERE document_id = '00000000-0000-0000-0000-000000000102')
        OR EXISTS (SELECT 1 FROM agent.conversations) OR EXISTS (SELECT 1 FROM agent.messages)
        OR EXISTS (SELECT 1 FROM agent.executions) OR EXISTS (SELECT 1 FROM integrations.connections)
        OR EXISTS (SELECT 1 FROM integrations.credentials) OR EXISTS (SELECT 1 FROM actions.actions)
        OR EXISTS (SELECT 1 FROM actions.action_versions)
        OR knowledge.soft_delete_document('00000000-0000-0000-0000-000000000102') OR agent.soft_delete_conversation('00000000-0000-0000-0000-000000000310') THEN
        RAISE EXCEPTION 'Admin visibility or private resource isolation was incorrect';
    END IF;
    UPDATE knowledge.documents SET name = 'Tenant admin update' WHERE id = '00000000-0000-0000-0000-000000000101';
    IF NOT FOUND THEN RAISE EXCEPTION 'Admin could not update own tenant company document'; END IF;
    PERFORM set_config('app.tenant_id', '00000000-0000-0000-0000-000000000002', true);
    PERFORM set_config('app.user_id', '00000000-0000-0000-0000-000000000021', true);
    IF (SELECT array_agg(id) FROM knowledge.documents) IS DISTINCT FROM ARRAY['00000000-0000-0000-0000-000000000105'::uuid] THEN
        RAISE EXCEPTION 'Other tenant did not see only its own company document';
    END IF;
END $$;
ROLLBACK;
