CREATE TABLE knowledge.documents (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    owner_user_id UUID NOT NULL,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    visibility VARCHAR(20) NOT NULL,
    -- V010 adds the circular (tenant_id, id, active_version_id) foreign key.
    active_version_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at TIMESTAMPTZ,
    CONSTRAINT pk_documents PRIMARY KEY (id),
    CONSTRAINT fk_documents_owner FOREIGN KEY (tenant_id, owner_user_id)
        REFERENCES identity.users (tenant_id, id),
    CONSTRAINT uq_documents_tenant_id UNIQUE (tenant_id, id),
    CONSTRAINT ck_documents_visibility CHECK (visibility IN ('COMPANY', 'PRIVATE'))
);

CREATE TABLE knowledge.document_versions (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    document_id UUID NOT NULL,
    version_number INTEGER NOT NULL,
    original_filename VARCHAR(255) NOT NULL,
    storage_key TEXT NOT NULL,
    content_type VARCHAR(100) NOT NULL,
    file_size_bytes BIGINT NOT NULL,
    checksum BYTEA NOT NULL,
    page_count INTEGER,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
    parser_version VARCHAR(100),
    chunking_version VARCHAR(50),
    embedding_model VARCHAR(150),
    embedding_model_revision VARCHAR(150),
    embedding_dimensions INTEGER,
    ingestion_config JSONB NOT NULL,
    error_code VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    processing_started_at TIMESTAMPTZ,
    indexed_at TIMESTAMPTZ,
    CONSTRAINT pk_document_versions PRIMARY KEY (id),
    CONSTRAINT fk_document_versions_document FOREIGN KEY (tenant_id, document_id)
        REFERENCES knowledge.documents (tenant_id, id),
    CONSTRAINT uq_document_versions_storage_key UNIQUE (storage_key),
    CONSTRAINT uq_document_versions_number UNIQUE (document_id, version_number),
    CONSTRAINT uq_document_versions_tenant_document_id UNIQUE (tenant_id, document_id, id),
    CONSTRAINT ck_document_versions_version_number CHECK (version_number > 0),
    CONSTRAINT ck_document_versions_content_type CHECK (content_type = 'application/pdf'),
    CONSTRAINT ck_document_versions_file_size CHECK (file_size_bytes > 0),
    CONSTRAINT ck_document_versions_checksum CHECK (octet_length(checksum) = 32),
    CONSTRAINT ck_document_versions_page_count CHECK (page_count > 0),
    CONSTRAINT ck_document_versions_chunk_count CHECK (chunk_count >= 0),
    CONSTRAINT ck_document_versions_embedding_dimensions CHECK (embedding_dimensions > 0),
    CONSTRAINT ck_document_versions_status CHECK (
        status IN ('PENDING', 'PROCESSING', 'READY', 'FAILED', 'SUPERSEDED', 'CANCELLED')
    )
);

CREATE UNIQUE INDEX uq_document_versions_active_ingestion
    ON knowledge.document_versions (document_id)
    WHERE status IN ('PENDING', 'PROCESSING');

CREATE TABLE knowledge.document_chunks (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    document_id UUID NOT NULL,
    document_version_id UUID NOT NULL,
    position INTEGER NOT NULL,
    content TEXT NOT NULL,
    section_path TEXT[] NOT NULL,
    section_heading TEXT NOT NULL,
    page_references INTEGER[] NOT NULL,
    token_count INTEGER NOT NULL,
    embedding_input_token_count INTEGER NOT NULL,
    content_hash BYTEA NOT NULL,
    embedding public.vector(384) NOT NULL,
    search_vector TSVECTOR GENERATED ALWAYS AS (
        setweight(to_tsvector('pg_catalog.english'::regconfig, section_heading), 'A')
        || setweight(to_tsvector('pg_catalog.english'::regconfig, content), 'B')
    ) STORED NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_document_chunks PRIMARY KEY (id),
    CONSTRAINT fk_document_chunks_version FOREIGN KEY (tenant_id, document_id, document_version_id)
        REFERENCES knowledge.document_versions (tenant_id, document_id, id),
    CONSTRAINT uq_document_chunks_version_position UNIQUE (document_version_id, position),
    CONSTRAINT uq_document_chunks_tenant_document_version_id UNIQUE (
        tenant_id, document_id, document_version_id, id
    ),
    CONSTRAINT ck_document_chunks_position CHECK (position >= 0),
    CONSTRAINT ck_document_chunks_page_references CHECK ((0 < ALL (page_references)) IS TRUE),
    CONSTRAINT ck_document_chunks_token_count CHECK (token_count > 0),
    CONSTRAINT ck_document_chunks_embedding_input_tokens CHECK (
        embedding_input_token_count BETWEEN 1 AND 512
    ),
    CONSTRAINT ck_document_chunks_content_hash CHECK (octet_length(content_hash) = 32)
);
