-- Only the lifecycle definer can advance the linked execution and event counter.
-- The approval FK already binds owner, action, version and payload hash.
GRANT SELECT (current_version_id,expires_at) ON actions.actions TO contextops_lifecycle_definer;
GRANT SELECT (tenant_id,user_id,action_id,action_version_id,decision,valid_until)
    ON actions.action_approvals TO contextops_lifecycle_definer;
CREATE POLICY owner_rejection_read ON actions.action_approvals FOR SELECT TO contextops_lifecycle_definer
    USING (tenant_id=identity.current_tenant_id() AND user_id=identity.current_user_id()
           AND decision='REJECTED');
CREATE POLICY rejection_events ON agent.execution_events FOR INSERT TO contextops_lifecycle_definer
    WITH CHECK (tenant_id=identity.current_tenant_id() AND user_id=identity.current_user_id()
                AND event_type IN ('action.completed','execution.completed'));
GRANT CREATE ON SCHEMA agent TO contextops_lifecycle_definer;
SET LOCAL ROLE contextops_lifecycle_definer;
CREATE FUNCTION agent.finish_rejected_action(proposal uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    tenant uuid := identity.current_tenant_id();
    actor uuid := identity.current_user_id();
    target uuid;
    seq bigint;
    attempt integer;
BEGIN
    IF NOT identity.is_active_employee() THEN RETURN false; END IF;
    UPDATE actions.actions a SET status='REJECTED', completed_at=now(), updated_at=now()
    FROM actions.action_approvals p
    WHERE a.id=proposal AND a.tenant_id=tenant AND a.user_id=actor
      AND p.tenant_id=tenant AND p.user_id=actor AND p.action_id=a.id
      AND p.action_version_id=a.current_version_id AND p.decision='REJECTED'
      AND a.status='AWAITING_APPROVAL' AND a.expires_at=p.valid_until
      AND a.expires_at>clock_timestamp()
    RETURNING a.execution_id INTO target;
    IF NOT FOUND THEN RETURN false; END IF;
    IF target IS NOT NULL THEN
        UPDATE agent.executions SET status='COMPLETED', completed_at=now(), updated_at=now(),
            next_event_sequence=next_event_sequence+2
        WHERE id=target AND tenant_id=tenant AND user_id=actor
          AND status='AWAITING_APPROVAL' AND cancel_requested_at IS NULL
        RETURNING next_event_sequence-2,generation_attempt INTO STRICT seq,attempt;
        INSERT INTO agent.execution_events
            (tenant_id,user_id,execution_id,sequence_number,event_type,payload)
        VALUES (tenant,actor,target,seq,'action.completed',
                jsonb_build_object('generation_attempt',attempt,'action_id',proposal,'status','REJECTED')),
               (tenant,actor,target,seq+1,'execution.completed',
                jsonb_build_object('generation_attempt',attempt));
    END IF;
    RETURN true;
END
$$;
REVOKE ALL ON FUNCTION agent.finish_rejected_action(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.finish_rejected_action(uuid) TO contextops_app;
RESET ROLE;
REVOKE CREATE ON SCHEMA agent FROM contextops_lifecycle_definer;
