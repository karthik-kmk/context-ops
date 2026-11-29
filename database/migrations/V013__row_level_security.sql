-- All tenant-business tables are forced, including internal credential and job tables.
-- Checkpoint data is closed until the dedicated checkpointer role and policies are provisioned.
DO $$
DECLARE
    relation regclass;
BEGIN
    FOREACH relation IN ARRAY ARRAY[
        'identity.tenants', 'identity.users', 'identity.sessions',
        'knowledge.documents', 'knowledge.document_versions', 'knowledge.document_chunks',
        'agent.conversations', 'agent.messages', 'agent.message_citations', 'agent.executions', 'agent.execution_events',
        'integrations.connections', 'integrations.credentials', 'integrations.oauth_states',
        'integrations.mcp_execution_grants', 'actions.actions', 'actions.action_versions',
        'actions.action_approvals', 'actions.action_attempts', 'infra.jobs', 'infra.outbox_events', 'audit.events',
        'checkpoints.checkpoints', 'checkpoints.checkpoint_blobs', 'checkpoints.checkpoint_writes'
    ]::regclass[] LOOP
        EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', relation);
    END LOOP;
END $$;

-- These owners have no login and are reached through narrowly scoped functions.
CREATE POLICY tenants_identity_read ON identity.tenants FOR SELECT TO contextops_identity_definer USING (true);
CREATE POLICY users_identity_read ON identity.users FOR SELECT TO contextops_identity_definer USING (true);
CREATE POLICY sessions_identity_read ON identity.sessions FOR SELECT TO contextops_identity_definer USING (true);
CREATE POLICY tenants_bootstrap_insert ON identity.tenants FOR INSERT TO contextops_identity_definer WITH CHECK (true);
CREATE POLICY users_bootstrap_insert ON identity.users FOR INSERT TO contextops_identity_definer WITH CHECK (true);

CREATE POLICY tenants_current_read ON identity.tenants FOR SELECT TO contextops_app, contextops_worker
    USING (id = (SELECT identity.current_tenant_id()));

CREATE POLICY users_directory_read ON identity.users FOR SELECT TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id())
           AND (id = (SELECT identity.current_user_id()) OR (SELECT identity.is_admin())));
CREATE POLICY users_insert ON identity.users FOR INSERT TO contextops_app
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND (SELECT identity.is_admin()));
CREATE POLICY users_update ON identity.users FOR UPDATE TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id())
           AND (id = (SELECT identity.current_user_id()) OR (SELECT identity.is_admin())))
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id())
                AND (id = (SELECT identity.current_user_id()) OR (SELECT identity.is_admin())));

CREATE POLICY sessions_select ON identity.sessions
    FOR SELECT TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY sessions_insert ON identity.sessions
    FOR INSERT TO contextops_app
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY sessions_update ON identity.sessions
    FOR UPDATE TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()))
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY sessions_delete ON identity.sessions
    FOR DELETE TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY sessions_retention_read ON identity.sessions FOR SELECT TO contextops_retention_definer
    USING (expires_at <= statement_timestamp());
CREATE POLICY sessions_retention_delete ON identity.sessions FOR DELETE TO contextops_retention_definer
    USING (expires_at <= statement_timestamp());
CREATE POLICY oauth_states_retention_read ON integrations.oauth_states FOR SELECT TO contextops_retention_definer
    USING (true);
CREATE POLICY oauth_states_retention_delete ON integrations.oauth_states FOR DELETE TO contextops_retention_definer
    USING (expires_at <= statement_timestamp());
CREATE POLICY grants_retention_read ON integrations.mcp_execution_grants FOR SELECT TO contextops_retention_definer
    USING (expires_at <= statement_timestamp() - interval '24 hours');
CREATE POLICY grants_retention_delete ON integrations.mcp_execution_grants FOR DELETE TO contextops_retention_definer
    USING (expires_at <= statement_timestamp() - interval '24 hours');

CREATE POLICY documents_read ON knowledge.documents FOR SELECT TO contextops_app, contextops_worker
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND deleted_at IS NULL
           AND (visibility = 'COMPANY' OR owner_user_id = (SELECT identity.current_user_id())));
CREATE POLICY documents_insert ON knowledge.documents FOR INSERT TO contextops_app
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND owner_user_id = (SELECT identity.current_user_id())
                AND deleted_at IS NULL AND (visibility = 'PRIVATE' OR (SELECT identity.is_admin())));
CREATE POLICY documents_update ON knowledge.documents FOR UPDATE TO contextops_app, contextops_worker
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND deleted_at IS NULL
           AND ((visibility = 'PRIVATE' AND owner_user_id = (SELECT identity.current_user_id()))
                OR (visibility = 'COMPANY' AND (SELECT identity.is_admin()))))
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND deleted_at IS NULL
                AND ((visibility = 'PRIVATE' AND owner_user_id = (SELECT identity.current_user_id()))
                     OR (visibility = 'COMPANY' AND (SELECT identity.is_admin()))));
CREATE POLICY documents_lifecycle_read ON knowledge.documents FOR SELECT TO contextops_lifecycle_definer USING (true);
CREATE POLICY documents_lifecycle_update ON knowledge.documents FOR UPDATE TO contextops_lifecycle_definer USING (true) WITH CHECK (true);

CREATE POLICY versions_read ON knowledge.document_versions FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (
        SELECT 1 FROM knowledge.documents AS d
        WHERE (d.tenant_id, d.id) = (document_versions.tenant_id, document_versions.document_id)
          AND ((d.active_version_id = document_versions.id AND document_versions.status = 'READY')
               OR (d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
               OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    ));

CREATE POLICY document_versions_insert ON knowledge.document_versions
    FOR INSERT TO contextops_app, contextops_worker
    WITH CHECK (status = 'PENDING' AND EXISTS (
        SELECT 1 FROM knowledge.documents AS d
        WHERE (d.tenant_id, d.id) = (document_versions.tenant_id, document_versions.document_id)
          AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
               OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    ));

CREATE POLICY document_versions_update ON knowledge.document_versions
    FOR UPDATE TO contextops_worker
    USING (EXISTS (
        SELECT 1 FROM knowledge.documents AS d
        WHERE (d.tenant_id, d.id) = (document_versions.tenant_id, document_versions.document_id)
          AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
               OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM knowledge.documents AS d
        WHERE (d.tenant_id, d.id) = (document_versions.tenant_id, document_versions.document_id)
          AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
               OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    ));

CREATE POLICY chunks_retrieval_read ON knowledge.document_chunks FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (
        SELECT 1 FROM knowledge.document_versions AS v
        JOIN knowledge.documents AS d ON (d.tenant_id, d.id, d.active_version_id) = (v.tenant_id, v.document_id, v.id)
        WHERE (v.tenant_id, v.document_id, v.id) =
              (document_chunks.tenant_id, document_chunks.document_id, document_chunks.document_version_id)
          AND v.status = 'READY'
    ));

CREATE POLICY document_chunks_staged_read ON knowledge.document_chunks
    FOR SELECT TO contextops_worker
    USING (EXISTS (
        SELECT 1 FROM knowledge.document_versions AS v
        JOIN knowledge.documents AS d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
        WHERE (v.tenant_id, v.document_id, v.id) =
              (document_chunks.tenant_id, document_chunks.document_id, document_chunks.document_version_id)
          AND v.status IN ('PENDING', 'PROCESSING')
          AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
               OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    ));

CREATE POLICY document_chunks_staged_insert ON knowledge.document_chunks
    FOR INSERT TO contextops_worker
    WITH CHECK (EXISTS (
        SELECT 1 FROM knowledge.document_versions AS v
        JOIN knowledge.documents AS d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
        WHERE (v.tenant_id, v.document_id, v.id) =
              (document_chunks.tenant_id, document_chunks.document_id, document_chunks.document_version_id)
          AND v.status IN ('PENDING', 'PROCESSING')
          AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
               OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    ));

CREATE POLICY document_chunks_staged_delete ON knowledge.document_chunks
    FOR DELETE TO contextops_worker
    USING (EXISTS (
        SELECT 1 FROM knowledge.document_versions AS v
        JOIN knowledge.documents AS d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
        WHERE (v.tenant_id, v.document_id, v.id) =
              (document_chunks.tenant_id, document_chunks.document_id, document_chunks.document_version_id)
          AND v.status IN ('PENDING', 'PROCESSING')
          AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
               OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    ));

CREATE POLICY conversations_read ON agent.conversations
    FOR SELECT TO contextops_app, contextops_worker
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()) AND deleted_at IS NULL);

CREATE POLICY conversations_create ON agent.conversations
    FOR INSERT TO contextops_app
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()) AND deleted_at IS NULL);

CREATE POLICY conversations_update ON agent.conversations
    FOR UPDATE TO contextops_app, contextops_worker
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()) AND deleted_at IS NULL)
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()) AND deleted_at IS NULL);

CREATE POLICY conversations_lifecycle_read ON agent.conversations
    FOR SELECT TO contextops_lifecycle_definer
    USING (true);

CREATE POLICY conversations_lifecycle_update ON agent.conversations
    FOR UPDATE TO contextops_lifecycle_definer
    USING (true)
    WITH CHECK (true);

CREATE POLICY messages_select ON agent.messages
    FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM agent.conversations AS c WHERE c.id = messages.conversation_id AND c.tenant_id = messages.tenant_id AND c.user_id = messages.user_id));

CREATE POLICY messages_insert ON agent.messages
    FOR INSERT TO contextops_app, contextops_worker
    WITH CHECK (EXISTS (SELECT 1 FROM agent.conversations AS c WHERE c.id = messages.conversation_id AND c.tenant_id = messages.tenant_id AND c.user_id = messages.user_id));

CREATE POLICY messages_update ON agent.messages
    FOR UPDATE TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM agent.conversations AS c WHERE c.id = messages.conversation_id AND c.tenant_id = messages.tenant_id AND c.user_id = messages.user_id))
    WITH CHECK (EXISTS (SELECT 1 FROM agent.conversations AS c WHERE c.id = messages.conversation_id AND c.tenant_id = messages.tenant_id AND c.user_id = messages.user_id));

CREATE POLICY executions_select ON agent.executions
    FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM agent.conversations AS c WHERE c.id = executions.conversation_id AND c.tenant_id = executions.tenant_id AND c.user_id = executions.user_id));

CREATE POLICY executions_insert ON agent.executions
    FOR INSERT TO contextops_app, contextops_worker
    WITH CHECK (EXISTS (SELECT 1 FROM agent.conversations AS c WHERE c.id = executions.conversation_id AND c.tenant_id = executions.tenant_id AND c.user_id = executions.user_id));

CREATE POLICY executions_update ON agent.executions
    FOR UPDATE TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM agent.conversations AS c WHERE c.id = executions.conversation_id AND c.tenant_id = executions.tenant_id AND c.user_id = executions.user_id))
    WITH CHECK (EXISTS (SELECT 1 FROM agent.conversations AS c WHERE c.id = executions.conversation_id AND c.tenant_id = executions.tenant_id AND c.user_id = executions.user_id));

CREATE POLICY message_citations_select ON agent.message_citations
    FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM agent.messages AS m WHERE m.id = message_citations.message_id AND m.tenant_id = message_citations.tenant_id AND m.user_id = message_citations.user_id)
        AND EXISTS (SELECT 1 FROM knowledge.documents AS d WHERE d.id = message_citations.document_id AND d.tenant_id = message_citations.tenant_id));

CREATE POLICY message_citations_insert ON agent.message_citations
    FOR INSERT TO contextops_worker
    WITH CHECK (EXISTS (SELECT 1 FROM agent.messages AS m WHERE m.id = message_citations.message_id AND m.tenant_id = message_citations.tenant_id AND m.user_id = message_citations.user_id)
        AND EXISTS (SELECT 1 FROM knowledge.documents AS d WHERE d.id = message_citations.document_id AND d.tenant_id = message_citations.tenant_id));

CREATE POLICY execution_events_select ON agent.execution_events
    FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM agent.executions AS e WHERE e.id = execution_events.execution_id AND e.tenant_id = execution_events.tenant_id AND e.user_id = execution_events.user_id));

CREATE POLICY execution_events_insert ON agent.execution_events
    FOR INSERT TO contextops_app, contextops_worker
    WITH CHECK (EXISTS (SELECT 1 FROM agent.executions AS e WHERE e.id = execution_events.execution_id AND e.tenant_id = execution_events.tenant_id AND e.user_id = execution_events.user_id));

CREATE POLICY connections_select ON integrations.connections
    FOR SELECT TO contextops_app, contextops_worker
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY connections_insert ON integrations.connections
    FOR INSERT TO contextops_app
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY connections_update ON integrations.connections
    FOR UPDATE TO contextops_app, contextops_worker
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()))
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY credentials_select ON integrations.credentials
    FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM integrations.connections AS c WHERE c.id = credentials.connection_id AND c.tenant_id = credentials.tenant_id AND c.user_id = credentials.user_id));

CREATE POLICY credentials_insert ON integrations.credentials
    FOR INSERT TO contextops_app
    WITH CHECK (EXISTS (SELECT 1 FROM integrations.connections AS c WHERE c.id = credentials.connection_id AND c.tenant_id = credentials.tenant_id AND c.user_id = credentials.user_id));

CREATE POLICY credentials_update ON integrations.credentials
    FOR UPDATE TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM integrations.connections AS c WHERE c.id = credentials.connection_id AND c.tenant_id = credentials.tenant_id AND c.user_id = credentials.user_id))
    WITH CHECK (EXISTS (SELECT 1 FROM integrations.connections AS c WHERE c.id = credentials.connection_id AND c.tenant_id = credentials.tenant_id AND c.user_id = credentials.user_id));

CREATE POLICY credentials_delete ON integrations.credentials
    FOR DELETE TO contextops_app
    USING (EXISTS (SELECT 1 FROM integrations.connections AS c WHERE c.id = credentials.connection_id AND c.tenant_id = credentials.tenant_id AND c.user_id = credentials.user_id));

CREATE POLICY oauth_states_select ON integrations.oauth_states
    FOR SELECT TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY oauth_states_insert ON integrations.oauth_states
    FOR INSERT TO contextops_app
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY oauth_states_update ON integrations.oauth_states
    FOR UPDATE TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()))
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY oauth_states_delete ON integrations.oauth_states
    FOR DELETE TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY actions_select ON actions.actions
    FOR SELECT TO contextops_app, contextops_worker
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY actions_insert ON actions.actions
    FOR INSERT TO contextops_app, contextops_worker
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY actions_update ON actions.actions
    FOR UPDATE TO contextops_app, contextops_worker
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()))
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND user_id = (SELECT identity.current_user_id()));

CREATE POLICY action_versions_select ON actions.action_versions
    FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM actions.actions AS a WHERE a.id = action_versions.action_id AND a.tenant_id = action_versions.tenant_id AND a.user_id = action_versions.user_id));

CREATE POLICY action_versions_insert ON actions.action_versions
    FOR INSERT TO contextops_app, contextops_worker
    WITH CHECK (EXISTS (SELECT 1 FROM actions.actions AS a WHERE a.id = action_versions.action_id AND a.tenant_id = action_versions.tenant_id AND a.user_id = action_versions.user_id));

CREATE POLICY action_approvals_select ON actions.action_approvals
    FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM actions.actions AS a WHERE a.id = action_approvals.action_id AND a.tenant_id = action_approvals.tenant_id AND a.user_id = action_approvals.user_id));

CREATE POLICY action_approvals_insert ON actions.action_approvals
    FOR INSERT TO contextops_app
    WITH CHECK (EXISTS (SELECT 1 FROM actions.actions AS a WHERE a.id = action_approvals.action_id AND a.tenant_id = action_approvals.tenant_id AND a.user_id = action_approvals.user_id)
        AND approved_by_user_id = (SELECT identity.current_user_id()));

CREATE POLICY action_attempts_select ON actions.action_attempts
    FOR SELECT TO contextops_app, contextops_worker
    USING (EXISTS (SELECT 1 FROM actions.actions AS a WHERE a.id = action_attempts.action_id AND a.tenant_id = action_attempts.tenant_id AND a.user_id = action_attempts.user_id));

CREATE POLICY action_attempts_insert ON actions.action_attempts
    FOR INSERT TO contextops_worker
    WITH CHECK (EXISTS (SELECT 1 FROM actions.actions AS a WHERE a.id = action_attempts.action_id AND a.tenant_id = action_attempts.tenant_id AND a.user_id = action_attempts.user_id));

CREATE POLICY action_attempts_update ON actions.action_attempts
    FOR UPDATE TO contextops_worker
    USING (EXISTS (SELECT 1 FROM actions.actions AS a WHERE a.id = action_attempts.action_id AND a.tenant_id = action_attempts.tenant_id AND a.user_id = action_attempts.user_id))
    WITH CHECK (EXISTS (SELECT 1 FROM actions.actions AS a WHERE a.id = action_attempts.action_id AND a.tenant_id = action_attempts.tenant_id AND a.user_id = action_attempts.user_id));

CREATE POLICY jobs_app_read ON infra.jobs
    FOR SELECT TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND owner_user_id = (SELECT identity.current_user_id()));

CREATE POLICY jobs_app_insert ON infra.jobs
    FOR INSERT TO contextops_app
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id()) AND owner_user_id = (SELECT identity.current_user_id()) AND status = 'PENDING');

CREATE POLICY jobs_worker_read ON infra.jobs
    FOR SELECT TO contextops_worker
    USING ((tenant_id = (SELECT identity.current_tenant_id()) AND owner_user_id = (SELECT identity.current_user_id()))
           OR (tenant_id IS NULL AND owner_user_id IS NULL AND job_type = 'SYSTEM_MAINTENANCE'));

CREATE POLICY jobs_worker_insert ON infra.jobs
    FOR INSERT TO contextops_worker
    WITH CHECK (((tenant_id = (SELECT identity.current_tenant_id()) AND owner_user_id = (SELECT identity.current_user_id()))
           OR (tenant_id IS NULL AND owner_user_id IS NULL AND job_type = 'SYSTEM_MAINTENANCE')) AND status = 'PENDING');

CREATE POLICY jobs_worker_update ON infra.jobs
    FOR UPDATE TO contextops_worker
    USING ((tenant_id = (SELECT identity.current_tenant_id()) AND owner_user_id = (SELECT identity.current_user_id()))
           OR (tenant_id IS NULL AND owner_user_id IS NULL AND job_type = 'SYSTEM_MAINTENANCE'))
    WITH CHECK ((tenant_id = (SELECT identity.current_tenant_id()) AND owner_user_id = (SELECT identity.current_user_id()))
           OR (tenant_id IS NULL AND owner_user_id IS NULL AND job_type = 'SYSTEM_MAINTENANCE'));

CREATE POLICY jobs_lookup ON infra.jobs
    FOR SELECT TO contextops_job_definer
    USING (status IN ('PENDING', 'QUEUED', 'RUNNING', 'RETRY_WAIT'));

CREATE POLICY outbox_events_insert ON infra.outbox_events FOR INSERT TO contextops_app, contextops_worker
    WITH CHECK (status = 'PENDING' AND EXISTS (
        SELECT 1 FROM infra.jobs AS j WHERE j.id = outbox_events.job_id
          AND j.tenant_id IS NOT DISTINCT FROM outbox_events.tenant_id
    ));

CREATE POLICY audit_events_sanitized_read ON audit.events FOR SELECT TO contextops_audit_reader
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND (SELECT identity.is_admin()));
CREATE POLICY audit_events_app_insert ON audit.events FOR INSERT TO contextops_app
    WITH CHECK (
        (actor_type = 'USER' AND tenant_id = (SELECT identity.current_tenant_id())
         AND actor_user_id = (SELECT identity.current_user_id()))
        OR (actor_type = 'ANONYMOUS' AND tenant_id IS NULL AND actor_user_id IS NULL)
    );
CREATE POLICY audit_events_worker_insert ON audit.events FOR INSERT TO contextops_worker
    WITH CHECK (
        (actor_type IN ('USER', 'SYSTEM') AND tenant_id = (SELECT identity.current_tenant_id())
         AND (actor_user_id = (SELECT identity.current_user_id()) OR (actor_type = 'SYSTEM' AND actor_user_id IS NULL)))
        OR (actor_type = 'SYSTEM' AND tenant_id IS NULL AND actor_user_id IS NULL)
    );
