-- Public has no privileges on application objects.
REVOKE ALL ON SCHEMA identity, knowledge, agent, integrations, actions, infra, audit, checkpoints FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA identity, knowledge, agent, integrations, actions, infra, checkpoints
    FROM PUBLIC;
REVOKE ALL ON audit.events FROM PUBLIC;

GRANT USAGE ON SCHEMA identity, knowledge, agent, integrations, actions, infra, audit
    TO contextops_app, contextops_worker;
GRANT USAGE ON SCHEMA identity, integrations TO contextops_maintenance;
GRANT USAGE ON SCHEMA public TO contextops_app, contextops_worker;
GRANT USAGE ON TYPE public.vector TO contextops_app, contextops_worker;
GRANT EXECUTE ON FUNCTION public.cosine_distance(public.vector, public.vector),
    public.vector(public.vector, integer, boolean),
    public.vector_in(cstring, oid, integer), public.vector_out(public.vector),
    public.vector_recv(internal, oid, integer), public.vector_send(public.vector)
TO contextops_app, contextops_worker;
GRANT EXECUTE ON FUNCTION public.array_to_vector(real[], integer, boolean) TO contextops_worker;

GRANT EXECUTE ON FUNCTION identity.current_tenant_id(), identity.current_user_id(),
    identity.is_active_employee(), identity.is_admin()
TO contextops_app, contextops_worker, contextops_lifecycle_definer, contextops_audit_reader;

GRANT USAGE ON SCHEMA identity TO contextops_identity_definer;
GRANT SELECT (id, slug, status), INSERT (name, slug) ON identity.tenants TO contextops_identity_definer;
GRANT SELECT (id, tenant_id, email, role, status, password_hash, must_change_password, temporary_password_expires_at),
    INSERT (tenant_id, email, full_name, password_hash, role, must_change_password)
ON identity.users TO contextops_identity_definer;
GRANT SELECT (id, tenant_id, user_id, token_hash, revoked_at, expires_at, last_seen_at)
ON identity.sessions TO contextops_identity_definer;

GRANT USAGE ON SCHEMA infra TO contextops_job_definer;
GRANT SELECT (id, tenant_id, owner_user_id, job_type, queue_name, status) ON infra.jobs TO contextops_job_definer;

GRANT USAGE ON SCHEMA identity, integrations TO contextops_retention_definer;
GRANT SELECT (id, expires_at), DELETE ON identity.sessions TO contextops_retention_definer;
GRANT SELECT (id, session_id, expires_at), DELETE ON integrations.oauth_states TO contextops_retention_definer;
GRANT SELECT (jti, expires_at), DELETE ON integrations.mcp_execution_grants TO contextops_retention_definer;

GRANT USAGE ON SCHEMA identity, knowledge, agent TO contextops_lifecycle_definer;
GRANT SELECT (id, tenant_id, owner_user_id, visibility, deleted_at), UPDATE (deleted_at, updated_at)
ON knowledge.documents TO contextops_lifecycle_definer;
GRANT SELECT (id, tenant_id, user_id, deleted_at), UPDATE (deleted_at, updated_at)
ON agent.conversations TO contextops_lifecycle_definer;

GRANT USAGE ON SCHEMA identity, audit TO contextops_audit_reader;
GRANT SELECT (id, tenant_id, actor_user_id, actor_type, event_type, resource_type, resource_id,
    outcome, correlation_id, created_at) ON audit.events TO contextops_audit_reader WITH GRANT OPTION;

SET LOCAL ROLE contextops_identity_definer;
GRANT EXECUTE ON FUNCTION identity.current_identity()
    TO contextops_app, contextops_worker, contextops_lifecycle_definer, contextops_audit_reader;
GRANT EXECUTE ON FUNCTION identity.lookup_login_user(text, text), identity.resolve_session(bytea) TO contextops_app;
GRANT EXECUTE ON FUNCTION identity.bootstrap_admin(text, text, text, text, text) TO contextops_maintenance;
RESET ROLE;

SET LOCAL ROLE contextops_job_definer;
GRANT EXECUTE ON FUNCTION infra.lookup_job_owner(uuid) TO contextops_worker;
RESET ROLE;

SET LOCAL ROLE contextops_retention_definer;
GRANT EXECUTE ON FUNCTION identity.purge_expired_sessions(), integrations.purge_expired_oauth_states(),
    integrations.purge_expired_grants() TO contextops_maintenance;
RESET ROLE;

SET LOCAL ROLE contextops_lifecycle_definer;
GRANT EXECUTE ON FUNCTION knowledge.soft_delete_document(uuid), agent.soft_delete_conversation(uuid) TO contextops_app;
RESET ROLE;

SET LOCAL ROLE contextops_audit_reader;
REVOKE ALL ON audit.sanitized_events FROM PUBLIC;
GRANT SELECT ON audit.sanitized_events TO contextops_app;
RESET ROLE;

GRANT SELECT ON identity.tenants TO contextops_app, contextops_worker;
GRANT SELECT (id, tenant_id, email, full_name, role, status, must_change_password, temporary_password_expires_at,
    password_changed_at, last_login_at, created_at, updated_at, deactivated_at),
    INSERT (id, tenant_id, email, full_name, password_hash, role, status, must_change_password,
        temporary_password_expires_at),
    UPDATE (email, full_name, password_hash, role, status, must_change_password, temporary_password_expires_at,
        password_changed_at, last_login_at, updated_at, deactivated_at)
ON identity.users TO contextops_app;
GRANT SELECT (id, tenant_id, user_id, created_at, last_seen_at, expires_at, revoked_at, revocation_reason),
    INSERT, UPDATE (last_seen_at, revoked_at, revocation_reason), DELETE
ON identity.sessions TO contextops_app;

GRANT SELECT ON knowledge.documents, knowledge.document_versions, knowledge.document_chunks
    TO contextops_app, contextops_worker;
GRANT INSERT (id, tenant_id, owner_user_id, name, description, visibility),
    UPDATE (name, description, updated_at) ON knowledge.documents TO contextops_app;
GRANT UPDATE (active_version_id, updated_at) ON knowledge.documents TO contextops_worker;
GRANT INSERT ON knowledge.document_versions TO contextops_app, contextops_worker;
GRANT UPDATE (page_count, chunk_count, status, parser_version, chunking_version, embedding_model,
    embedding_model_revision, embedding_dimensions, error_code, updated_at, processing_started_at, indexed_at)
ON knowledge.document_versions TO contextops_worker;
GRANT INSERT, DELETE ON knowledge.document_chunks TO contextops_worker;

GRANT SELECT ON agent.conversations, agent.messages, agent.message_citations, agent.executions, agent.execution_events
    TO contextops_app, contextops_worker;
GRANT INSERT (id, tenant_id, user_id, title, mode), UPDATE (title, next_message_sequence, updated_at, last_message_at)
ON agent.conversations TO contextops_app;
GRANT UPDATE (title, next_message_sequence, updated_at, last_message_at) ON agent.conversations TO contextops_worker;
GRANT INSERT, UPDATE (execution_id) ON agent.messages TO contextops_app, contextops_worker;
GRANT INSERT, UPDATE (cancel_requested_at, updated_at) ON agent.executions TO contextops_app;
GRANT UPDATE (status, llm_call_count, tool_call_count, input_tokens, output_tokens, active_processing_ms,
    generation_attempt, next_event_sequence, error_code, updated_at, started_at, completed_at)
ON agent.executions TO contextops_worker;
GRANT INSERT ON agent.execution_events TO contextops_app, contextops_worker;
GRANT INSERT ON agent.message_citations TO contextops_worker;

GRANT SELECT ON integrations.connections, integrations.credentials TO contextops_app, contextops_worker;
GRANT INSERT, UPDATE (provider_account_id, provider_email, status, granted_scopes, connection_version,
    connected_at, disconnected_at, last_success_at, last_error_code, updated_at)
ON integrations.connections TO contextops_app;
GRANT UPDATE (status, last_success_at, last_error_code, updated_at) ON integrations.connections TO contextops_worker;
GRANT INSERT, DELETE ON integrations.credentials TO contextops_app;
GRANT UPDATE (encrypted_access_token, access_token_nonce, encrypted_refresh_token, refresh_token_nonce,
    access_token_expires_at, encryption_key_version, credential_version, last_refreshed_at, updated_at)
ON integrations.credentials TO contextops_app, contextops_worker;
GRANT SELECT, INSERT, UPDATE (consumed_at), DELETE ON integrations.oauth_states TO contextops_app;

GRANT SELECT ON actions.actions, actions.action_versions, actions.action_approvals, actions.action_attempts
    TO contextops_app, contextops_worker;
GRANT INSERT, UPDATE (status, current_version_id, updated_at, completed_at) ON actions.actions TO contextops_app;
GRANT INSERT, UPDATE (status, updated_at, completed_at) ON actions.actions TO contextops_worker;
GRANT INSERT ON actions.action_versions TO contextops_app, contextops_worker;
GRANT INSERT ON actions.action_approvals TO contextops_app;
GRANT INSERT, UPDATE (status, mcp_grant_jti, provider_message_id, provider_thread_id, provider_draft_id,
    provider_http_status, error_code, reconciliation_count, dispatch_started_at, completed_at, last_reconciled_at)
ON actions.action_attempts TO contextops_worker;

GRANT SELECT ON infra.jobs TO contextops_app, contextops_worker;
GRANT INSERT (id, tenant_id, owner_user_id, job_type, resource_id, queue_name, deduplication_key,
    priority, max_attempts, available_at, correlation_id) ON infra.jobs TO contextops_app, contextops_worker;
GRANT UPDATE (status, attempt_count, claim_token, available_at, lease_expires_at, last_heartbeat_at,
    last_error_code, updated_at, queued_at, started_at, completed_at) ON infra.jobs TO contextops_worker;
GRANT INSERT (id, tenant_id, job_id, event_type, aggregate_type, aggregate_id, payload, available_at)
ON infra.outbox_events TO contextops_app, contextops_worker;

GRANT INSERT ON audit.events TO contextops_app, contextops_worker;
