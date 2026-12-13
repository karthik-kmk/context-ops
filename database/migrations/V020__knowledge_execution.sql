-- Extend V019 delivery without opening the other interactive job types.
CREATE UNIQUE INDEX uq_knowledge_outbox_attempt ON infra.outbox_events(job_id, job_attempt)
    WHERE event_type='job.requested' AND aggregate_type='execution';
CREATE POLICY knowledge_dispatch_read ON infra.jobs FOR SELECT TO contextops_dispatcher
    USING (queue_name='interactive' AND job_type='KNOWLEDGE_EXECUTION');
CREATE POLICY knowledge_dispatch_queue ON infra.jobs FOR UPDATE TO contextops_dispatcher
    USING (queue_name='interactive' AND job_type='KNOWLEDGE_EXECUTION'
           AND status IN ('PENDING','QUEUED','RETRY_WAIT'))
    WITH CHECK (queue_name='interactive' AND job_type='KNOWLEDGE_EXECUTION' AND status='QUEUED');
CREATE POLICY knowledge_dispatch_events ON infra.outbox_events TO contextops_dispatcher
    USING (event_type='job.requested' AND aggregate_type='execution' AND EXISTS (
        SELECT 1 FROM infra.jobs j WHERE j.id=outbox_events.job_id
          AND j.tenant_id=outbox_events.tenant_id AND j.queue_name='interactive'));

GRANT CREATE ON SCHEMA infra TO contextops_job_definer;
SET LOCAL ROLE contextops_job_definer;
CREATE FUNCTION infra.expired_knowledge_jobs(after_id uuid)
RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT id FROM infra.jobs WHERE job_type='KNOWLEDGE_EXECUTION' AND status='RUNNING'
      AND lease_expires_at <= statement_timestamp() AND (after_id IS NULL OR id>after_id)
    ORDER BY id LIMIT 50
$$;
REVOKE ALL ON FUNCTION infra.expired_knowledge_jobs(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION infra.expired_knowledge_jobs(uuid) TO contextops_worker;
RESET ROLE;
REVOKE CREATE ON SCHEMA infra FROM contextops_job_definer;

GRANT SELECT (id,conversation_id,next_event_sequence,generation_attempt),
    UPDATE (status,completed_at,next_event_sequence) ON agent.executions TO contextops_lifecycle_definer;
GRANT INSERT ON agent.execution_events TO contextops_lifecycle_definer;
GRANT SELECT (execution_id) ON actions.actions TO contextops_lifecycle_definer;
GRANT SELECT (owner_user_id) ON infra.jobs TO contextops_lifecycle_definer;
CREATE POLICY execution_owner_lifecycle ON agent.executions TO contextops_lifecycle_definer
    USING (tenant_id=identity.current_tenant_id() AND user_id=identity.current_user_id());
CREATE POLICY cancellation_event ON agent.execution_events FOR INSERT TO contextops_lifecycle_definer
    WITH CHECK (tenant_id=identity.current_tenant_id() AND user_id=identity.current_user_id()
                AND event_type='execution.cancelled');
CREATE POLICY action_owner_lifecycle ON actions.actions TO contextops_lifecycle_definer
    USING (tenant_id=identity.current_tenant_id() AND user_id=identity.current_user_id());
CREATE POLICY attempt_owner_lifecycle ON actions.action_attempts TO contextops_lifecycle_definer
    USING (tenant_id=identity.current_tenant_id() AND user_id=identity.current_user_id());
CREATE POLICY knowledge_job_lifecycle ON infra.jobs TO contextops_lifecycle_definer
    USING (tenant_id=identity.current_tenant_id() AND owner_user_id=identity.current_user_id()
           AND job_type='KNOWLEDGE_EXECUTION');

GRANT CREATE ON SCHEMA agent TO contextops_lifecycle_definer;
SET LOCAL ROLE contextops_lifecycle_definer;
-- Serialize final citation checks with soft deletion and active-version switches.
-- Ordinary employees have no UPDATE policy on company documents, so a worker
-- cannot take these row locks directly. Return no document data.
CREATE FUNCTION agent.lock_answer_sources(versions uuid[]) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    locked integer;
BEGIN
    IF cardinality(versions) NOT BETWEEN 1 AND 20 THEN RETURN false; END IF;
    PERFORM d.id FROM knowledge.documents d
    WHERE d.tenant_id=identity.current_tenant_id() AND d.deleted_at IS NULL
      AND (d.visibility='COMPANY' OR d.owner_user_id=identity.current_user_id())
      AND d.active_version_id=ANY(versions)
    ORDER BY d.id FOR SHARE;
    GET DIAGNOSTICS locked = ROW_COUNT;
    RETURN locked=cardinality(versions);
END
$$;
REVOKE ALL ON FUNCTION agent.lock_answer_sources(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.lock_answer_sources(uuid[]) TO contextops_worker;

-- A null execution means delete. Both paths serialize with submission and finalization.
CREATE FUNCTION agent.cancel_owned_work(chat uuid, target uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    tenant uuid := identity.current_tenant_id();
    actor uuid := identity.current_user_id();
    changed record;
BEGIN
    PERFORM id FROM agent.conversations WHERE id=chat AND tenant_id=tenant
        AND user_id=actor AND deleted_at IS NULL FOR UPDATE;
    IF NOT FOUND OR NOT identity.is_active_employee() THEN RETURN false; END IF;

    -- Lock the action and prepared attempt before checking the dispatch boundary.
    PERFORM a.id FROM actions.actions a JOIN agent.executions e ON e.id=a.execution_id
      WHERE e.conversation_id=chat AND a.tenant_id=tenant AND a.user_id=actor
        AND (target IS NULL OR e.id=target) FOR UPDATE OF a;
    PERFORM p.action_id FROM actions.action_attempts p JOIN actions.actions a ON a.id=p.action_id
      JOIN agent.executions e ON e.id=a.execution_id
      WHERE e.conversation_id=chat AND a.tenant_id=tenant AND a.user_id=actor
        AND (target IS NULL OR e.id=target) FOR UPDATE OF p;
    WITH cancelled AS (
        UPDATE actions.actions a SET status='CANCELLED',updated_at=now(),completed_at=now()
        FROM agent.executions e WHERE e.id=a.execution_id AND e.conversation_id=chat
          AND a.tenant_id=tenant AND a.user_id=actor AND (target IS NULL OR e.id=target)
          AND a.status IN ('PROPOSED','AWAITING_APPROVAL','APPROVED','EXECUTING')
          AND NOT EXISTS (SELECT 1 FROM actions.action_attempts p WHERE p.action_id=a.id
              AND (p.dispatch_started_at IS NOT NULL OR p.status IN ('DISPATCHING','UNCERTAIN','SUCCEEDED')))
        RETURNING a.id
    )
    UPDATE actions.action_attempts p SET status='CANCELLED',completed_at=now()
      FROM cancelled WHERE p.action_id=cancelled.id AND p.status='PREPARED'
        AND p.dispatch_started_at IS NULL AND p.tenant_id=tenant AND p.user_id=actor;

    FOR changed IN
        UPDATE agent.executions e SET status='CANCELLED',cancel_requested_at=coalesce(cancel_requested_at,now()),
          completed_at=now(),updated_at=now(),next_event_sequence=next_event_sequence+1
        WHERE conversation_id=chat AND tenant_id=tenant AND user_id=actor
          AND (target IS NULL OR e.id=target)
          AND status IN ('QUEUED','RUNNING','AWAITING_APPROVAL','AWAITING_ACTION')
          AND NOT EXISTS (SELECT 1 FROM actions.actions a WHERE a.execution_id=e.id
                          AND a.status IN ('EXECUTING','UNCERTAIN','SUCCEEDED'))
          AND NOT EXISTS (SELECT 1 FROM actions.actions a JOIN actions.action_attempts p ON p.action_id=a.id
                          WHERE a.execution_id=e.id AND (p.dispatch_started_at IS NOT NULL
                            OR p.status IN ('DISPATCHING','UNCERTAIN','SUCCEEDED')))
        RETURNING e.id,e.next_event_sequence-1 AS seq,e.generation_attempt
    LOOP
        UPDATE infra.jobs SET status='CANCELLED',claim_token=NULL,lease_expires_at=NULL,
          completed_at=now(),updated_at=now() WHERE tenant_id=tenant AND owner_user_id=actor
          AND resource_id=changed.id AND job_type='KNOWLEDGE_EXECUTION'
          AND status IN ('PENDING','QUEUED','RUNNING','RETRY_WAIT');
        INSERT INTO agent.execution_events(tenant_id,user_id,execution_id,sequence_number,event_type,payload)
        VALUES (tenant,actor,changed.id,changed.seq,'execution.cancelled',
                jsonb_build_object('generation_attempt',changed.generation_attempt));
    END LOOP;
    IF target IS NULL THEN
        UPDATE agent.conversations SET deleted_at=now(),updated_at=now() WHERE id=chat;
    END IF;
    RETURN true;
END
$$;
REVOKE ALL ON FUNCTION agent.cancel_owned_work(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.cancel_owned_work(uuid,uuid) TO contextops_app;
CREATE OR REPLACE FUNCTION agent.soft_delete_conversation(conversation_uuid uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT agent.cancel_owned_work(conversation_uuid,NULL)
$$;
RESET ROLE;
REVOKE CREATE ON SCHEMA agent FROM contextops_lifecycle_definer;
