CREATE INDEX idx_users_tenant_status_role ON identity.users (tenant_id, status, role);
CREATE INDEX idx_users_tenant_created ON identity.users (tenant_id, created_at DESC, id DESC);
CREATE INDEX idx_sessions_expires ON identity.sessions (expires_at);

CREATE INDEX idx_documents_tenant_created
    ON knowledge.documents (tenant_id, created_at DESC, id DESC) WHERE deleted_at IS NULL;
CREATE INDEX idx_documents_tenant_owner ON knowledge.documents (tenant_id, owner_user_id);
CREATE INDEX idx_documents_tenant_visibility
    ON knowledge.documents (tenant_id, visibility) WHERE deleted_at IS NULL;
CREATE INDEX idx_document_versions_tenant_status ON knowledge.document_versions (tenant_id, status);
CREATE INDEX idx_document_chunks_search_vector ON knowledge.document_chunks USING GIN (search_vector);

CREATE INDEX idx_conversations_tenant_user_updated
    ON agent.conversations (tenant_id, user_id, updated_at DESC, id DESC) WHERE deleted_at IS NULL;
CREATE INDEX idx_conversations_tenant_user_mode
    ON agent.conversations (tenant_id, user_id, mode) WHERE deleted_at IS NULL;
CREATE INDEX idx_messages_execution ON agent.messages (execution_id) WHERE execution_id IS NOT NULL;
CREATE INDEX idx_executions_conversation_created ON agent.executions (conversation_id, created_at DESC);
CREATE INDEX idx_executions_status_updated ON agent.executions (status, updated_at);
CREATE INDEX idx_executions_terminal_completed ON agent.executions (completed_at)
    WHERE status IN ('COMPLETED', 'FAILED', 'CANCELLED');
CREATE INDEX idx_message_citations_document ON agent.message_citations (document_id, document_version_id);
CREATE INDEX idx_message_citations_chunk ON agent.message_citations (chunk_id) WHERE chunk_id IS NOT NULL;

CREATE INDEX idx_connections_tenant_status ON integrations.connections (tenant_id, status);
CREATE INDEX idx_oauth_states_expires ON integrations.oauth_states (expires_at);
CREATE INDEX idx_oauth_states_tenant_user_session ON integrations.oauth_states (tenant_id, user_id, session_id);
CREATE INDEX idx_mcp_execution_grants_expires ON integrations.mcp_execution_grants (expires_at);
CREATE INDEX idx_mcp_execution_grants_connection_consumed
    ON integrations.mcp_execution_grants (connection_id, consumed_at);
CREATE INDEX idx_mcp_execution_grants_execution
    ON integrations.mcp_execution_grants (execution_id) WHERE execution_id IS NOT NULL;
CREATE INDEX idx_mcp_execution_grants_action
    ON integrations.mcp_execution_grants (action_id) WHERE action_id IS NOT NULL;

CREATE INDEX idx_actions_tenant_user_created ON actions.actions (tenant_id, user_id, created_at DESC, id DESC);
CREATE INDEX idx_actions_tenant_user_status ON actions.actions (tenant_id, user_id, status);
CREATE INDEX idx_actions_status_expires ON actions.actions (status, expires_at);
CREATE INDEX idx_actions_connection_status ON actions.actions (connection_id, status);
CREATE INDEX idx_actions_completed ON actions.actions (completed_at) WHERE completed_at IS NOT NULL;
CREATE INDEX idx_action_attempts_approval ON actions.action_attempts (approval_id);
CREATE INDEX idx_action_attempts_version ON actions.action_attempts (action_version_id);
CREATE INDEX idx_action_attempts_status_reconciled ON actions.action_attempts (status, last_reconciled_at);

CREATE INDEX idx_jobs_status_available ON infra.jobs (status, available_at);
CREATE INDEX idx_jobs_running_lease ON infra.jobs (lease_expires_at) WHERE status = 'RUNNING';
CREATE INDEX idx_jobs_status_queued ON infra.jobs (status, queued_at);
CREATE INDEX idx_jobs_tenant_owner_created ON infra.jobs (tenant_id, owner_user_id, created_at DESC);
CREATE INDEX idx_jobs_type_resource ON infra.jobs (job_type, resource_id);
CREATE INDEX idx_jobs_status_completed ON infra.jobs (status, completed_at);
CREATE INDEX idx_outbox_events_job ON infra.outbox_events (job_id);
CREATE INDEX idx_outbox_events_pending_available
    ON infra.outbox_events (available_at, created_at) WHERE status = 'PENDING';
CREATE INDEX idx_outbox_events_publishing_lease
    ON infra.outbox_events (lease_expires_at) WHERE status = 'PUBLISHING';
CREATE INDEX idx_outbox_events_published_at
    ON infra.outbox_events (published_at) WHERE status = 'PUBLISHED';

CREATE INDEX idx_audit_events_tenant_created ON audit.events (tenant_id, created_at DESC, id DESC);
CREATE INDEX idx_audit_events_tenant_actor_created ON audit.events (tenant_id, actor_user_id, created_at DESC);
CREATE INDEX idx_audit_events_resource ON audit.events (resource_type, resource_id);
CREATE INDEX idx_audit_events_correlation ON audit.events (correlation_id);
CREATE INDEX idx_audit_events_created ON audit.events (created_at);
