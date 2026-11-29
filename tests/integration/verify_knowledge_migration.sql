\set ON_ERROR_STOP on
\set VERBOSITY terse

BEGIN;

DO $$
DECLARE
    tenant_a UUID;
    tenant_b UUID;
    owner_a UUID;
    document_a UUID;
    other_document UUID;
    version_a UUID;
    chunk_a UUID;
    actual_search_vector TSVECTOR;
    probe RECORD;
    rejected_constraint TEXT;
BEGIN
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Knowledge fixture A', 'knowledge-a-' || gen_random_uuid()) RETURNING id INTO tenant_a;
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Knowledge fixture B', 'knowledge-b-' || gen_random_uuid()) RETURNING id INTO tenant_b;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (tenant_a, 'fixture@example.invalid', 'Knowledge fixture', 'synthetic-fixture')
    RETURNING id INTO owner_a;

    INSERT INTO knowledge.documents (tenant_id, owner_user_id, name, visibility)
    VALUES (tenant_a, owner_a, 'First fixture', 'PRIVATE') RETURNING id INTO document_a;
    INSERT INTO knowledge.documents (tenant_id, owner_user_id, name, visibility)
    VALUES (tenant_a, owner_a, 'Second fixture', 'COMPANY') RETURNING id INTO other_document;

    INSERT INTO knowledge.document_versions (
        tenant_id, document_id, version_number, original_filename, storage_key,
        content_type, file_size_bytes, checksum, ingestion_config
    ) VALUES (
        tenant_a, document_a, 1, 'fixture.pdf', 'fixture/' || document_a,
        'application/pdf', 256, sha256(uuid_send(document_a)), '{}'::jsonb
    ) RETURNING id INTO version_a;

    INSERT INTO knowledge.document_chunks (
        tenant_id, document_id, document_version_id, position, content, section_path,
        section_heading, page_references, token_count, embedding_input_token_count,
        content_hash, embedding
    ) VALUES (
        tenant_a, document_a, version_a, 0, 'the policies', ARRAY['Running'],
        'Running', ARRAY[1], 2, 5, sha256(convert_to('the policies', 'UTF8')),
        array_fill(0::real, ARRAY[384])::public.vector
    ) RETURNING id, search_vector INTO chunk_a, actual_search_vector;

    IF actual_search_vector IS DISTINCT FROM '''polici'':3B ''run'':1A'::tsvector THEN
        RAISE EXCEPTION 'Unexpected lexemes, positions, or weights in generated search vector';
    END IF;

    FOR probe IN
        SELECT * FROM (VALUES
            ('ck_documents_visibility', 'UPDATE knowledge.documents SET visibility = ''PUBLIC'' WHERE id = $1'),
            ('fk_documents_owner', 'UPDATE knowledge.documents SET tenant_id = $4 WHERE id = $2'),
            ('ck_document_versions_status', 'UPDATE knowledge.document_versions SET status = ''UNKNOWN'' WHERE id = $3'),
            ('fk_document_versions_document', 'INSERT INTO knowledge.document_versions (tenant_id, document_id, version_number, original_filename, storage_key, content_type, file_size_bytes, checksum, ingestion_config, status) SELECT $4, document_id, 2, original_filename, storage_key || ''-other'', content_type, file_size_bytes, checksum, ingestion_config, ''FAILED'' FROM knowledge.document_versions WHERE id = $3'),
            ('uq_document_versions_active_ingestion', 'INSERT INTO knowledge.document_versions (tenant_id, document_id, version_number, original_filename, storage_key, content_type, file_size_bytes, checksum, ingestion_config, status) SELECT tenant_id, document_id, 2, original_filename, storage_key || ''-other'', content_type, file_size_bytes, checksum, ingestion_config, ''PROCESSING'' FROM knowledge.document_versions WHERE id = $3'),
            ('uq_document_chunks_version_position', 'INSERT INTO knowledge.document_chunks (tenant_id, document_id, document_version_id, position, content, section_path, section_heading, page_references, token_count, embedding_input_token_count, content_hash, embedding) SELECT tenant_id, document_id, document_version_id, position, content, section_path, section_heading, page_references, token_count, embedding_input_token_count, content_hash, embedding FROM knowledge.document_chunks WHERE id = $5'),
            ('fk_document_chunks_version', 'UPDATE knowledge.document_chunks SET tenant_id = $4 WHERE id = $5'),
            ('fk_document_chunks_version', 'UPDATE knowledge.document_chunks SET document_id = $2 WHERE id = $5'),
            ('ck_document_chunks_page_references', 'UPDATE knowledge.document_chunks SET page_references = ARRAY[1,0] WHERE id = $5'),
            ('ck_document_chunks_page_references', 'UPDATE knowledge.document_chunks SET page_references = ARRAY[1,NULL] WHERE id = $5'),
            ('ck_document_chunks_embedding_input_tokens', 'UPDATE knowledge.document_chunks SET embedding_input_token_count = 513 WHERE id = $5')
        ) AS cases (constraint_name, statement)
    LOOP
        BEGIN
            EXECUTE probe.statement USING document_a, other_document, version_a, tenant_b, chunk_a;
            RAISE EXCEPTION 'Expected constraint % to reject the probe', probe.constraint_name;
        EXCEPTION WHEN integrity_constraint_violation THEN
            GET STACKED DIAGNOSTICS rejected_constraint = CONSTRAINT_NAME;
            IF rejected_constraint IS DISTINCT FROM probe.constraint_name THEN
                RAISE EXCEPTION 'Expected constraint %, got %', probe.constraint_name, rejected_constraint;
            END IF;
        END;
    END LOOP;

    BEGIN
        UPDATE knowledge.document_chunks SET embedding = '[0,0,0]'::public.vector WHERE id = chunk_a;
        RAISE EXCEPTION 'Expected the vector typmod to reject three dimensions';
    EXCEPTION WHEN SQLSTATE '22000' THEN
        NULL;
    END;

    UPDATE knowledge.document_versions SET status = 'READY' WHERE id = version_a;
    UPDATE knowledge.documents SET active_version_id = version_a WHERE id = document_a;
END $$;

ROLLBACK;
