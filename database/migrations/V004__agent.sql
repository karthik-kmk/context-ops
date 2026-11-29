CREATE TABLE agent.conversations (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    title VARCHAR(200) NOT NULL,
    mode VARCHAR(20) NOT NULL,
    next_message_sequence BIGINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_message_at TIMESTAMPTZ,
    deleted_at TIMESTAMPTZ,
    CONSTRAINT pk_conversations PRIMARY KEY (id),
    CONSTRAINT fk_conversations_user FOREIGN KEY (tenant_id, user_id)
        REFERENCES identity.users (tenant_id, id),
    CONSTRAINT uq_conversations_tenant_user_id UNIQUE (tenant_id, user_id, id),
    CONSTRAINT ck_conversations_mode CHECK (mode IN ('KNOWLEDGE', 'AGENT')),
    CONSTRAINT ck_conversations_next_message_sequence CHECK (next_message_sequence > 0)
);

CREATE TABLE agent.messages (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    conversation_id UUID NOT NULL,
    -- V010 adds the circular foreign key to the execution in this conversation.
    execution_id UUID,
    sequence_number BIGINT NOT NULL,
    role VARCHAR(20) NOT NULL,
    content TEXT NOT NULL,
    status VARCHAR(20) NOT NULL,
    answer_status VARCHAR(30),
    client_message_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_messages PRIMARY KEY (id),
    CONSTRAINT fk_messages_conversation FOREIGN KEY (tenant_id, user_id, conversation_id)
        REFERENCES agent.conversations (tenant_id, user_id, id),
    CONSTRAINT uq_messages_conversation_sequence UNIQUE (conversation_id, sequence_number),
    CONSTRAINT uq_messages_conversation_client_id UNIQUE (conversation_id, client_message_id),
    CONSTRAINT uq_messages_tenant_user_id UNIQUE (tenant_id, user_id, id),
    CONSTRAINT uq_messages_tenant_user_conversation_id UNIQUE (tenant_id, user_id, conversation_id, id),
    CONSTRAINT ck_messages_sequence CHECK (sequence_number > 0),
    CONSTRAINT ck_messages_role CHECK (role IN ('USER', 'ASSISTANT')),
    CONSTRAINT ck_messages_status CHECK (status IN ('COMPLETED', 'REDACTED')),
    CONSTRAINT ck_messages_answer_status CHECK (
        answer_status IN ('ANSWERED', 'PARTIAL', 'INSUFFICIENT_EVIDENCE')
    )
);

CREATE UNIQUE INDEX uq_messages_assistant_execution
    ON agent.messages (execution_id) WHERE role = 'ASSISTANT' AND execution_id IS NOT NULL;

CREATE TABLE agent.executions (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    conversation_id UUID NOT NULL,
    input_message_id UUID NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'QUEUED',
    llm_provider VARCHAR(50) NOT NULL,
    llm_model VARCHAR(150) NOT NULL,
    llm_call_count INTEGER NOT NULL DEFAULT 0,
    tool_call_count INTEGER NOT NULL DEFAULT 0,
    input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    active_processing_ms BIGINT NOT NULL DEFAULT 0,
    generation_attempt INTEGER NOT NULL DEFAULT 0,
    next_event_sequence BIGINT NOT NULL DEFAULT 1,
    error_code VARCHAR(100),
    correlation_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    cancel_requested_at TIMESTAMPTZ,
    CONSTRAINT pk_executions PRIMARY KEY (id),
    CONSTRAINT fk_executions_conversation FOREIGN KEY (tenant_id, user_id, conversation_id)
        REFERENCES agent.conversations (tenant_id, user_id, id),
    CONSTRAINT fk_executions_input_message FOREIGN KEY (tenant_id, user_id, conversation_id, input_message_id)
        REFERENCES agent.messages (tenant_id, user_id, conversation_id, id),
    CONSTRAINT uq_executions_input_message UNIQUE (input_message_id),
    CONSTRAINT uq_executions_tenant_user_id UNIQUE (tenant_id, user_id, id),
    CONSTRAINT uq_executions_tenant_user_conversation_id UNIQUE (tenant_id, user_id, conversation_id, id),
    CONSTRAINT ck_executions_status CHECK (
        status IN ('QUEUED', 'RUNNING', 'AWAITING_APPROVAL', 'AWAITING_ACTION',
                   'COMPLETED', 'FAILED', 'CANCELLED')
    ),
    CONSTRAINT ck_executions_counters CHECK (
        llm_call_count >= 0 AND tool_call_count >= 0 AND input_tokens >= 0 AND output_tokens >= 0
        AND active_processing_ms >= 0 AND generation_attempt >= 0
    ),
    CONSTRAINT ck_executions_next_event_sequence CHECK (next_event_sequence > 0)
);

CREATE UNIQUE INDEX uq_executions_active_conversation
    ON agent.executions (conversation_id)
    WHERE status IN ('QUEUED', 'RUNNING', 'AWAITING_APPROVAL', 'AWAITING_ACTION');

CREATE TABLE agent.message_citations (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    message_id UUID NOT NULL,
    citation_number INTEGER NOT NULL,
    document_id UUID NOT NULL,
    document_version_id UUID NOT NULL,
    chunk_id UUID,
    page_references INTEGER[] NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_message_citations PRIMARY KEY (id),
    CONSTRAINT fk_message_citations_message FOREIGN KEY (tenant_id, user_id, message_id)
        REFERENCES agent.messages (tenant_id, user_id, id),
    CONSTRAINT fk_message_citations_version FOREIGN KEY (tenant_id, document_id, document_version_id)
        REFERENCES knowledge.document_versions (tenant_id, document_id, id),
    CONSTRAINT fk_message_citations_chunk FOREIGN KEY (tenant_id, document_id, document_version_id, chunk_id)
        REFERENCES knowledge.document_chunks (tenant_id, document_id, document_version_id, id)
        ON DELETE SET NULL (chunk_id),
    CONSTRAINT uq_message_citations_number UNIQUE (message_id, citation_number),
    CONSTRAINT ck_message_citations_number CHECK (citation_number > 0),
    CONSTRAINT ck_message_citations_page_references CHECK ((0 < ALL (page_references)) IS TRUE)
);

CREATE TABLE agent.execution_events (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    execution_id UUID NOT NULL,
    sequence_number BIGINT NOT NULL,
    event_type VARCHAR(80) NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_execution_events PRIMARY KEY (id),
    CONSTRAINT fk_execution_events_execution FOREIGN KEY (tenant_id, user_id, execution_id)
        REFERENCES agent.executions (tenant_id, user_id, id),
    CONSTRAINT uq_execution_events_execution_sequence UNIQUE (execution_id, sequence_number),
    CONSTRAINT ck_execution_events_sequence CHECK (sequence_number > 0)
);
