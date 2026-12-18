-- Keep read consumption separate. V010 binds the action to this tenant and user.
CREATE POLICY mcp_consume_write ON integrations.mcp_execution_grants
    FOR INSERT TO contextops_mcp WITH CHECK (
        tenant_id::text = current_setting('mcp.tenant_id', true)
        AND user_id::text = current_setting('mcp.user_id', true)
        AND action_id IS NOT NULL
        AND operation IN ('create_draft', 'send_email', 'reply_to_thread')
        AND expires_at = issued_at + interval '60 seconds'
        AND issued_at <= clock_timestamp() AND expires_at > clock_timestamp()
        AND consumed_at = statement_timestamp()
    );
