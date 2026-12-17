-- V020's execution outbox policy already follows visible interactive jobs.
CREATE POLICY agent_dispatch_read ON infra.jobs FOR SELECT TO contextops_dispatcher
    USING (queue_name='interactive' AND job_type='AGENT_EXECUTION');
CREATE POLICY agent_dispatch_queue ON infra.jobs FOR UPDATE TO contextops_dispatcher
    USING (queue_name='interactive' AND job_type='AGENT_EXECUTION'
           AND status IN ('PENDING','QUEUED','RETRY_WAIT'))
    WITH CHECK (queue_name='interactive' AND job_type='AGENT_EXECUTION' AND status='QUEUED');

GRANT CREATE ON SCHEMA infra TO contextops_job_definer;
SET LOCAL ROLE contextops_job_definer;
CREATE FUNCTION infra.expired_interactive_jobs(after_id uuid)
RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT id FROM infra.jobs WHERE job_type IN ('KNOWLEDGE_EXECUTION','AGENT_EXECUTION')
      AND queue_name='interactive' AND status='RUNNING' AND lease_expires_at<=statement_timestamp()
      AND (after_id IS NULL OR id>after_id) ORDER BY id LIMIT 50
$$;
REVOKE ALL ON FUNCTION infra.expired_interactive_jobs(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION infra.expired_interactive_jobs(uuid) TO contextops_worker;
RESET ROLE;
REVOKE CREATE ON SCHEMA infra FROM contextops_job_definer;

-- Cover cancel_owned_work, soft deletion and employee deactivation in the same transaction.
CREATE POLICY agent_job_lifecycle ON infra.jobs TO contextops_lifecycle_definer
    USING (tenant_id=identity.current_tenant_id() AND job_type='AGENT_EXECUTION'
           AND (owner_user_id=identity.current_user_id() OR identity.is_admin()));
GRANT CREATE ON SCHEMA agent TO contextops_lifecycle_definer;
SET LOCAL ROLE contextops_lifecycle_definer;
CREATE FUNCTION agent.cancel_interactive_job() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    UPDATE infra.jobs SET status='CANCELLED',claim_token=NULL,lease_expires_at=NULL,
        updated_at=now(),completed_at=now()
    WHERE tenant_id=NEW.tenant_id AND owner_user_id=NEW.user_id AND resource_id=NEW.id
      AND job_type='AGENT_EXECUTION' AND status IN ('PENDING','QUEUED','RUNNING','RETRY_WAIT');
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION agent.cancel_interactive_job() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.cancel_interactive_job() TO contextops_migrator;
RESET ROLE;
REVOKE CREATE ON SCHEMA agent FROM contextops_lifecycle_definer;
CREATE TRIGGER cancel_interactive_job AFTER UPDATE OF cancel_requested_at,status ON agent.executions
    FOR EACH ROW WHEN (NEW.status='CANCELLED' OR NEW.cancel_requested_at IS NOT NULL)
    EXECUTE FUNCTION agent.cancel_interactive_job();

-- Gmail evidence is a version-bound provider reference, never a copy of the email.
CREATE TABLE agent.mail_citations (
    tenant_id uuid NOT NULL, user_id uuid NOT NULL, message_id uuid NOT NULL,
    citation_number integer NOT NULL CHECK (citation_number BETWEEN 1 AND 50),
    connection_id uuid NOT NULL, connection_version integer NOT NULL CHECK (connection_version>0),
    gmail_message_id varchar(512) NOT NULL CHECK (gmail_message_id ~ '^[A-Za-z0-9_~-]+$'),
    gmail_thread_id varchar(512) NOT NULL CHECK (gmail_thread_id ~ '^[A-Za-z0-9_~-]+$'),
    PRIMARY KEY (message_id,citation_number),
    FOREIGN KEY (tenant_id,user_id,message_id) REFERENCES agent.messages(tenant_id,user_id,id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id,user_id,connection_id) REFERENCES integrations.connections(tenant_id,user_id,id)
);
ALTER TABLE agent.mail_citations ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent.mail_citations FORCE ROW LEVEL SECURITY;
CREATE POLICY mail_citation_read ON agent.mail_citations FOR SELECT TO contextops_worker,contextops_app
    USING (tenant_id=identity.current_tenant_id() AND user_id=identity.current_user_id()
        AND EXISTS (SELECT 1 FROM agent.messages m WHERE m.id=mail_citations.message_id AND m.role='ASSISTANT')
        AND EXISTS (SELECT 1 FROM integrations.connections c WHERE c.id=mail_citations.connection_id
            AND c.connection_version=mail_citations.connection_version AND c.status='CONNECTED'));
CREATE POLICY mail_citation_insert ON agent.mail_citations FOR INSERT TO contextops_worker
    WITH CHECK (tenant_id=identity.current_tenant_id() AND user_id=identity.current_user_id()
        AND EXISTS (SELECT 1 FROM agent.messages m WHERE m.id=mail_citations.message_id AND m.role='ASSISTANT')
        AND EXISTS (SELECT 1 FROM integrations.connections c WHERE c.id=mail_citations.connection_id
            AND c.connection_version=mail_citations.connection_version AND c.status='CONNECTED'));
GRANT SELECT ON agent.mail_citations TO contextops_app,contextops_worker;
GRANT INSERT ON agent.mail_citations TO contextops_worker;
