-- These column grants support row locks and narrowly scoped lifecycle writes.
GRANT UPDATE (updated_at) ON identity.tenants, identity.users TO contextops_identity_definer;

CREATE POLICY tenants_employee_lifecycle_lock ON identity.tenants FOR UPDATE
    TO contextops_identity_definer
    USING (id = (SELECT tenant_id FROM identity.current_identity() WHERE role = 'ADMIN'))
    WITH CHECK (false);

CREATE POLICY users_dispatch_owner_lock ON identity.users FOR UPDATE
    TO contextops_identity_definer
    USING ((tenant_id, id) = (SELECT tenant_id, user_id FROM identity.current_identity()))
    WITH CHECK (false);

GRANT USAGE ON SCHEMA actions TO contextops_lifecycle_definer;
GRANT SELECT (id, tenant_id, status) ON identity.users TO contextops_lifecycle_definer;
GRANT SELECT (id, tenant_id, user_id, revoked_at), UPDATE (revoked_at, revocation_reason)
    ON identity.sessions TO contextops_lifecycle_definer;
GRANT SELECT (tenant_id, user_id, status, cancel_requested_at), UPDATE (cancel_requested_at, updated_at)
    ON agent.executions TO contextops_lifecycle_definer;
GRANT SELECT (id, tenant_id, user_id, status), UPDATE (status, completed_at, updated_at)
    ON actions.actions TO contextops_lifecycle_definer;
GRANT SELECT (tenant_id, user_id, action_id, status, dispatch_started_at), UPDATE (status, completed_at)
    ON actions.action_attempts TO contextops_lifecycle_definer;

CREATE POLICY users_employee_lifecycle_read ON identity.users FOR SELECT
    TO contextops_lifecycle_definer
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND (SELECT identity.is_admin()));

-- UPDATE also requires SELECT visibility under forced RLS.
CREATE POLICY sessions_employee_lifecycle ON identity.sessions FOR ALL
    TO contextops_lifecycle_definer
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND (SELECT identity.is_admin()));

CREATE POLICY executions_employee_lifecycle ON agent.executions FOR ALL
    TO contextops_lifecycle_definer
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND (SELECT identity.is_admin()));

CREATE POLICY actions_employee_lifecycle ON actions.actions FOR ALL
    TO contextops_lifecycle_definer
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND (SELECT identity.is_admin()));

CREATE POLICY attempts_employee_lifecycle ON actions.action_attempts FOR ALL
    TO contextops_lifecycle_definer
    USING (tenant_id = (SELECT identity.current_tenant_id()) AND (SELECT identity.is_admin()));

CREATE FUNCTION identity.lock_employee_lifecycle() RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM t.id
    FROM identity.tenants AS t
    JOIN identity.current_identity() AS actor ON actor.tenant_id = t.id
    WHERE actor.role = 'ADMIN'
    FOR NO KEY UPDATE OF t;
    -- Recheck after any wait on the tenant row.
    RETURN FOUND AND EXISTS (SELECT 1 FROM identity.current_identity() WHERE role = 'ADMIN');
END
$$;

CREATE FUNCTION identity.lock_active_dispatch_owner() RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM u.id
    FROM identity.users AS u
    JOIN identity.current_identity() AS actor ON (actor.tenant_id, actor.user_id) = (u.tenant_id, u.id)
    WHERE u.status = 'ACTIVE'
    FOR UPDATE OF u;
    RETURN FOUND AND EXISTS (SELECT 1 FROM identity.current_identity());
END
$$;

CREATE FUNCTION identity.revoke_employee_sessions(target_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    tenant uuid := identity.current_tenant_id();
BEGIN
    IF NOT identity.is_admin() OR target_id IS NULL OR target_id = identity.current_user_id()
       OR NOT EXISTS (SELECT 1 FROM identity.users WHERE tenant_id = tenant AND id = target_id)
    THEN
        RAISE EXCEPTION 'Employee session revocation denied' USING ERRCODE = '42501';
    END IF;
    UPDATE identity.sessions
    SET revoked_at = clock_timestamp(), revocation_reason = 'EMPLOYEE_LIFECYCLE'
    WHERE tenant_id = tenant AND user_id = target_id AND revoked_at IS NULL;
END
$$;

CREATE FUNCTION identity.invalidate_deactivated_employee_work(target_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    tenant uuid := identity.current_tenant_id();
    changed_at timestamptz := clock_timestamp();
BEGIN
    IF NOT identity.is_admin() OR target_id IS NULL OR target_id = identity.current_user_id()
       OR NOT EXISTS (
           SELECT 1 FROM identity.users WHERE tenant_id = tenant AND id = target_id AND status = 'INACTIVE'
       )
    THEN
        RAISE EXCEPTION 'Employee work invalidation denied' USING ERRCODE = '42501';
    END IF;

    UPDATE agent.executions
    SET cancel_requested_at = changed_at, updated_at = changed_at
    WHERE tenant_id = tenant AND user_id = target_id AND cancel_requested_at IS NULL
      AND status IN ('QUEUED', 'RUNNING', 'AWAITING_APPROVAL', 'AWAITING_ACTION');

    WITH cancelled AS (
        UPDATE actions.actions AS action
        SET status = 'CANCELLED', updated_at = changed_at, completed_at = changed_at
        WHERE action.tenant_id = tenant AND action.user_id = target_id
          AND action.status IN ('PROPOSED', 'AWAITING_APPROVAL', 'APPROVED', 'EXECUTING')
          AND NOT EXISTS (
              SELECT 1 FROM actions.action_attempts AS attempt
              WHERE (attempt.tenant_id, attempt.user_id, attempt.action_id) =
                    (action.tenant_id, action.user_id, action.id)
                AND (attempt.status IN ('DISPATCHING', 'UNCERTAIN', 'SUCCEEDED')
                     OR (attempt.status = 'PREPARED' AND attempt.dispatch_started_at IS NOT NULL))
          )
        RETURNING action.id
    )
    UPDATE actions.action_attempts AS attempt
    SET status = 'CANCELLED', completed_at = changed_at
    FROM cancelled
    WHERE attempt.tenant_id = tenant AND attempt.user_id = target_id AND attempt.action_id = cancelled.id
      AND attempt.status = 'PREPARED' AND attempt.dispatch_started_at IS NULL;
END
$$;

REVOKE EXECUTE ON FUNCTION identity.lock_employee_lifecycle(), identity.lock_active_dispatch_owner(),
    identity.revoke_employee_sessions(uuid), identity.invalidate_deactivated_employee_work(uuid) FROM PUBLIC;

GRANT CREATE ON SCHEMA identity TO contextops_identity_definer, contextops_lifecycle_definer;
ALTER FUNCTION identity.lock_employee_lifecycle() OWNER TO contextops_identity_definer;
ALTER FUNCTION identity.lock_active_dispatch_owner() OWNER TO contextops_identity_definer;
ALTER FUNCTION identity.revoke_employee_sessions(uuid) OWNER TO contextops_lifecycle_definer;
ALTER FUNCTION identity.invalidate_deactivated_employee_work(uuid) OWNER TO contextops_lifecycle_definer;
REVOKE CREATE ON SCHEMA identity FROM contextops_identity_definer, contextops_lifecycle_definer;

SET LOCAL ROLE contextops_identity_definer;
GRANT EXECUTE ON FUNCTION identity.lock_employee_lifecycle() TO contextops_app;
GRANT EXECUTE ON FUNCTION identity.lock_active_dispatch_owner() TO contextops_worker;
RESET ROLE;

SET LOCAL ROLE contextops_lifecycle_definer;
GRANT EXECUTE ON FUNCTION identity.revoke_employee_sessions(uuid),
    identity.invalidate_deactivated_employee_work(uuid) TO contextops_app;
RESET ROLE;
