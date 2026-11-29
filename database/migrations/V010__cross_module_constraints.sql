ALTER TABLE knowledge.documents
    ADD CONSTRAINT fk_documents_active_version
    FOREIGN KEY (tenant_id, id, active_version_id)
    REFERENCES knowledge.document_versions (tenant_id, document_id, id);

ALTER TABLE agent.messages
    ADD CONSTRAINT fk_messages_execution
    FOREIGN KEY (tenant_id, user_id, conversation_id, execution_id)
    REFERENCES agent.executions (tenant_id, user_id, conversation_id, id);

ALTER TABLE actions.actions
    ADD CONSTRAINT fk_actions_current_version
    FOREIGN KEY (tenant_id, user_id, id, current_version_id)
    REFERENCES actions.action_versions (tenant_id, user_id, action_id, id)
    DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE integrations.mcp_execution_grants
    ADD CONSTRAINT fk_mcp_execution_grants_action
    FOREIGN KEY (tenant_id, user_id, action_id)
    REFERENCES actions.actions (tenant_id, user_id, id);
