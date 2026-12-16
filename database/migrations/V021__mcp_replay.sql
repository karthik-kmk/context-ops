GRANT USAGE ON SCHEMA integrations TO contextops_mcp;
GRANT INSERT ON integrations.mcp_execution_grants TO contextops_mcp;
CREATE POLICY mcp_consume_read ON integrations.mcp_execution_grants
    FOR INSERT TO contextops_mcp WITH CHECK (
        tenant_id::text = current_setting('mcp.tenant_id', true)
        AND user_id::text = current_setting('mcp.user_id', true)
        AND action_id IS NULL
        AND operation IN ('search_emails', 'get_email', 'get_email_thread')
        AND expires_at = issued_at + interval '60 seconds'
        AND issued_at <= clock_timestamp() AND expires_at > clock_timestamp()
        AND consumed_at = statement_timestamp()
    );
