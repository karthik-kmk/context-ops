-- V020 covers interactive execution events, including newly visible resume jobs.
GRANT SELECT (job_type) ON infra.jobs TO contextops_dispatcher;
CREATE POLICY action_dispatch_read ON infra.jobs FOR SELECT TO contextops_dispatcher
    USING (current_setting('app.action_queue',true)=queue_name
           AND job_type IN ('ACTION_EXECUTION','ACTION_RECONCILIATION','AGENT_RESUME'));
CREATE POLICY action_dispatch_queue ON infra.jobs FOR UPDATE TO contextops_dispatcher
    USING (current_setting('app.action_queue',true)=queue_name
           AND job_type IN ('ACTION_EXECUTION','ACTION_RECONCILIATION','AGENT_RESUME')
           AND status IN ('PENDING','QUEUED','RETRY_WAIT'))
    WITH CHECK (job_type IN ('ACTION_EXECUTION','ACTION_RECONCILIATION','AGENT_RESUME') AND status='QUEUED');
CREATE POLICY action_dispatch_events ON infra.outbox_events TO contextops_dispatcher
    USING (event_type='job.requested' AND aggregate_type='action' AND EXISTS (
        SELECT 1 FROM infra.jobs j WHERE j.id=outbox_events.job_id
          AND j.tenant_id=outbox_events.tenant_id AND j.queue_name='actions'));
CREATE UNIQUE INDEX uq_action_outbox_attempt ON infra.outbox_events(job_id,job_attempt)
    WHERE event_type='job.requested' AND aggregate_type='action';
CREATE UNIQUE INDEX uq_action_reconciliation_active ON infra.jobs(resource_id)
    WHERE job_type='ACTION_RECONCILIATION' AND status IN ('PENDING','QUEUED','RUNNING','RETRY_WAIT');

GRANT CREATE ON SCHEMA infra TO contextops_job_definer;
SET LOCAL ROLE contextops_job_definer;
CREATE FUNCTION infra.expired_action_jobs(after_id uuid, resume boolean)
RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT id FROM infra.jobs WHERE status='RUNNING' AND lease_expires_at<=statement_timestamp()
      AND ((resume AND job_type='AGENT_RESUME') OR (NOT resume AND queue_name='actions'))
      AND (after_id IS NULL OR id>after_id) ORDER BY id LIMIT 50
$$;
REVOKE ALL ON FUNCTION infra.expired_action_jobs(uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION infra.expired_action_jobs(uuid,boolean) TO contextops_worker;
RESET ROLE;
REVOKE CREATE ON SCHEMA infra FROM contextops_job_definer;

CREATE POLICY mcp_consume_reconciliation ON integrations.mcp_execution_grants
    FOR INSERT TO contextops_mcp WITH CHECK (
        tenant_id::text=current_setting('mcp.tenant_id',true)
        AND user_id::text=current_setting('mcp.user_id',true)
        AND operation='reconcile_action' AND action_id IS NOT NULL
        AND expires_at=issued_at+interval '60 seconds'
        AND issued_at<=clock_timestamp() AND expires_at>clock_timestamp()
        AND consumed_at=statement_timestamp()
    );

-- Inactive identities cannot enter the normal authenticated UoW. The non-login
-- recovery role can only retire an expired claim, never issue a grant or read mail.
GRANT USAGE ON SCHEMA identity,actions,audit TO contextops_job_definer;
GRANT SELECT(id,tenant_id,status) ON identity.users TO contextops_job_definer;
CREATE POLICY recovery_inactive ON identity.users FOR SELECT TO contextops_job_definer
    USING (status='INACTIVE');
GRANT SELECT(resource_id,correlation_id),UPDATE(status,completed_at,updated_at,last_error_code,claim_token,lease_expires_at)
    ON infra.jobs TO contextops_job_definer;
-- PostgreSQL rechecks SELECT visibility on the resulting row as well.
CREATE POLICY retired_inactive_job ON infra.jobs FOR SELECT TO contextops_job_definer
    USING (job_type='ACTION_EXECUTION' AND status='FAILED' AND EXISTS (
        SELECT 1 FROM identity.users u WHERE u.tenant_id=jobs.tenant_id AND u.id=jobs.owner_user_id AND u.status='INACTIVE'));
CREATE POLICY retire_inactive_job ON infra.jobs FOR UPDATE TO contextops_job_definer
    USING (job_type='ACTION_EXECUTION' AND status='RUNNING' AND lease_expires_at<=statement_timestamp()
           AND EXISTS (SELECT 1 FROM identity.users u WHERE u.tenant_id=jobs.tenant_id AND u.id=jobs.owner_user_id AND u.status='INACTIVE'))
    WITH CHECK (job_type='ACTION_EXECUTION' AND status='FAILED');
GRANT SELECT(id,tenant_id,user_id,status),UPDATE(status,updated_at) ON actions.actions TO contextops_job_definer;
CREATE POLICY recover_inactive_action ON actions.actions TO contextops_job_definer
    USING (status IN ('EXECUTING','UNCERTAIN') AND EXISTS (SELECT 1 FROM identity.users u
           WHERE u.tenant_id=actions.tenant_id AND u.id=actions.user_id AND u.status='INACTIVE'))
    WITH CHECK (status='UNCERTAIN');
GRANT SELECT(action_id,tenant_id,user_id,status,dispatch_started_at),UPDATE(status,completed_at,error_code)
    ON actions.action_attempts TO contextops_job_definer;
CREATE POLICY recover_inactive_attempt ON actions.action_attempts TO contextops_job_definer
    USING (status IN ('DISPATCHING','UNCERTAIN') AND EXISTS (SELECT 1 FROM actions.actions a
           WHERE a.id=action_attempts.action_id AND a.tenant_id=action_attempts.tenant_id AND a.user_id=action_attempts.user_id))
    WITH CHECK (status='UNCERTAIN');
GRANT INSERT ON audit.events TO contextops_job_definer;
CREATE POLICY audit_inactive_recovery ON audit.events FOR INSERT TO contextops_job_definer
    WITH CHECK (actor_type='SYSTEM' AND actor_user_id IS NULL AND event_type='action.uncertain'
        AND outcome='UNCERTAIN' AND resource_type='action' AND EXISTS (
            SELECT 1 FROM actions.actions a WHERE a.tenant_id=events.tenant_id AND a.id=events.resource_id AND a.status='UNCERTAIN'));
GRANT CREATE ON SCHEMA infra TO contextops_job_definer;
SET LOCAL ROLE contextops_job_definer;
CREATE FUNCTION infra.recover_inactive_dispatch(target uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    work record;
BEGIN
    SELECT j.tenant_id,j.owner_user_id,j.resource_id,j.correlation_id INTO work
    FROM infra.jobs j JOIN identity.users u ON u.tenant_id=j.tenant_id AND u.id=j.owner_user_id
    WHERE j.id=target AND j.job_type='ACTION_EXECUTION' AND j.status='RUNNING'
      AND j.lease_expires_at<=statement_timestamp() AND u.status='INACTIVE';
    IF NOT FOUND THEN RETURN; END IF;
    UPDATE actions.actions SET status='UNCERTAIN',updated_at=clock_timestamp()
      WHERE tenant_id=work.tenant_id AND user_id=work.owner_user_id AND id=work.resource_id AND status='EXECUTING';
    IF NOT FOUND THEN RETURN; END IF;
    UPDATE actions.action_attempts SET status='UNCERTAIN',completed_at=clock_timestamp(),error_code='GMAIL_OUTCOME_UNCERTAIN'
      WHERE tenant_id=work.tenant_id AND user_id=work.owner_user_id AND action_id=work.resource_id
        AND status='DISPATCHING' AND dispatch_started_at IS NOT NULL;
    IF NOT FOUND THEN RAISE EXCEPTION 'Expired dispatch mismatch'; END IF;
    UPDATE infra.jobs SET status='FAILED',completed_at=clock_timestamp(),updated_at=clock_timestamp(),
      last_error_code='GMAIL_OUTCOME_UNCERTAIN',claim_token=NULL,lease_expires_at=NULL
      WHERE id=target AND status='RUNNING' AND lease_expires_at<=statement_timestamp();
    IF NOT FOUND THEN RAISE EXCEPTION 'Expired dispatch fence lost'; END IF;
    INSERT INTO audit.events(tenant_id,actor_type,event_type,resource_type,resource_id,outcome,metadata,correlation_id)
      VALUES(work.tenant_id,'SYSTEM','action.uncertain','action',work.resource_id,'UNCERTAIN','{}',work.correlation_id);
END
$$;
REVOKE ALL ON FUNCTION infra.recover_inactive_dispatch(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION infra.recover_inactive_dispatch(uuid) TO contextops_worker;
RESET ROLE;
REVOKE CREATE ON SCHEMA infra FROM contextops_job_definer;
