CREATE FUNCTION identity.current_identity()
RETURNS TABLE (tenant_id uuid, user_id uuid, role varchar)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
    WITH context AS (
        SELECT current_setting('app.tenant_id', true) AS tenant_setting,
               current_setting('app.user_id', true) AS user_setting
    )
    SELECT u.tenant_id, u.id, u.role
    FROM context
    JOIN identity.users AS u
      ON u.id = CASE WHEN pg_input_is_valid(user_setting, 'uuid') THEN user_setting::uuid END
     AND u.tenant_id = CASE WHEN pg_input_is_valid(tenant_setting, 'uuid') THEN tenant_setting::uuid END
    JOIN identity.tenants AS t ON t.id = u.tenant_id
    WHERE t.status = 'ACTIVE' AND u.status = 'ACTIVE'
$$;

CREATE FUNCTION identity.current_tenant_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$ SELECT tenant_id FROM identity.current_identity() $$;

CREATE FUNCTION identity.current_user_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$ SELECT user_id FROM identity.current_identity() $$;

CREATE FUNCTION identity.is_active_employee() RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$ SELECT EXISTS (SELECT 1 FROM identity.current_identity()) $$;

CREATE FUNCTION identity.is_admin() RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$ SELECT coalesce((SELECT role = 'ADMIN' FROM identity.current_identity()), false) $$;

CREATE FUNCTION identity.lookup_login_user(tenant_slug text, login_email text)
RETURNS TABLE (tenant_id uuid, user_id uuid, role varchar, password_hash text,
               must_change_password boolean, temporary_password_expires_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
    SELECT u.tenant_id, u.id, u.role, u.password_hash,
           u.must_change_password, u.temporary_password_expires_at
    FROM identity.tenants AS t
    JOIN identity.users AS u ON u.tenant_id = t.id
    WHERE t.slug = tenant_slug AND u.email = lower(btrim(login_email))
      AND t.status = 'ACTIVE' AND u.status = 'ACTIVE'
$$;

CREATE FUNCTION identity.resolve_session(p_token_hash bytea)
RETURNS TABLE (session_id uuid, tenant_id uuid, user_id uuid, role varchar,
               must_change_password boolean, expires_at timestamptz, last_seen_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
    SELECT s.id, s.tenant_id, s.user_id, u.role, u.must_change_password, s.expires_at, s.last_seen_at
    FROM identity.sessions AS s
    JOIN identity.users AS u ON (u.tenant_id, u.id) = (s.tenant_id, s.user_id)
    JOIN identity.tenants AS t ON t.id = u.tenant_id
    WHERE s.token_hash = p_token_hash AND s.revoked_at IS NULL
      AND s.expires_at > statement_timestamp()
      AND s.last_seen_at > statement_timestamp() - interval '2 hours'
      AND u.status = 'ACTIVE' AND t.status = 'ACTIVE'
$$;

CREATE FUNCTION identity.bootstrap_admin(tenant_name text, tenant_slug text,
                                         admin_email text, admin_name text, admin_password_hash text)
RETURNS TABLE (tenant_id uuid, user_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    new_tenant uuid;
    new_user uuid;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Initial administrator bootstrap requires READ COMMITTED'
            USING ERRCODE = '25000';
    END IF;
    PERFORM pg_advisory_xact_lock(1129270868, 2);
    IF EXISTS (SELECT 1 FROM identity.tenants) THEN
        RETURN;
    END IF;
    IF admin_password_hash IS NULL OR admin_password_hash NOT LIKE '$argon2id$%' THEN
        RAISE EXCEPTION 'Bootstrap requires an Argon2id password hash' USING ERRCODE = '22023';
    END IF;
    INSERT INTO identity.tenants (name, slug) VALUES (tenant_name, tenant_slug) RETURNING id INTO new_tenant;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash, role, must_change_password)
    VALUES (new_tenant, lower(btrim(admin_email)), admin_name, admin_password_hash, 'ADMIN', false)
    RETURNING id INTO new_user;
    RETURN QUERY SELECT new_tenant, new_user;
END $$;

CREATE FUNCTION identity.guard_user_admin_fields() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    IF (NEW.role, NEW.status, NEW.deactivated_at) IS DISTINCT FROM (OLD.role, OLD.status, OLD.deactivated_at)
        AND current_user = 'contextops_app' AND NOT identity.is_admin() THEN
        RAISE EXCEPTION 'Only an administrator can change employee access' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_users_admin_fields
    BEFORE UPDATE OF role, status, deactivated_at ON identity.users
    FOR EACH ROW EXECUTE FUNCTION identity.guard_user_admin_fields();

CREATE FUNCTION infra.lookup_job_owner(job_uuid uuid)
RETURNS TABLE (tenant_id uuid, owner_user_id uuid, job_type varchar, queue_name varchar)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
    SELECT j.tenant_id, j.owner_user_id, j.job_type, j.queue_name
    FROM infra.jobs AS j
    WHERE j.id = job_uuid AND j.status IN ('PENDING', 'QUEUED', 'RUNNING', 'RETRY_WAIT')
$$;

CREATE FUNCTION identity.purge_expired_sessions() RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
    WITH removed AS (
        DELETE FROM identity.sessions AS s
        WHERE s.id IN (
            SELECT candidate.id FROM identity.sessions AS candidate
            WHERE candidate.expires_at <= statement_timestamp()
              AND NOT EXISTS (SELECT 1 FROM integrations.oauth_states AS state WHERE state.session_id = candidate.id)
            ORDER BY candidate.expires_at, candidate.id LIMIT 100
        ) RETURNING s.id
    )
    SELECT count(*) FROM removed
$$;

CREATE FUNCTION integrations.purge_expired_oauth_states() RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
    WITH removed AS (
        DELETE FROM integrations.oauth_states AS state
        WHERE state.id IN (
            SELECT id FROM integrations.oauth_states
            WHERE expires_at <= statement_timestamp() ORDER BY expires_at, id LIMIT 100
        ) RETURNING state.id
    )
    SELECT count(*) FROM removed
$$;

CREATE FUNCTION integrations.purge_expired_grants() RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
    WITH removed AS (
        DELETE FROM integrations.mcp_execution_grants AS grant_row
        WHERE grant_row.jti IN (
            SELECT jti FROM integrations.mcp_execution_grants
            WHERE expires_at <= statement_timestamp() - interval '24 hours'
            ORDER BY expires_at, jti LIMIT 100
        ) RETURNING grant_row.jti
    )
    SELECT count(*) FROM removed
$$;

CREATE FUNCTION knowledge.soft_delete_document(document_uuid uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
    WITH deleted AS (
        UPDATE knowledge.documents AS d SET deleted_at = statement_timestamp(), updated_at = statement_timestamp()
        WHERE d.id = document_uuid AND d.deleted_at IS NULL
          AND d.tenant_id = identity.current_tenant_id()
          AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = identity.current_user_id())
               OR (d.visibility = 'COMPANY' AND identity.is_admin()))
        RETURNING d.id
    )
    SELECT EXISTS (SELECT 1 FROM deleted)
$$;

CREATE FUNCTION agent.soft_delete_conversation(conversation_uuid uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
    WITH deleted AS (
        UPDATE agent.conversations AS c SET deleted_at = statement_timestamp(), updated_at = statement_timestamp()
        WHERE c.id = conversation_uuid AND c.deleted_at IS NULL
          AND c.tenant_id = identity.current_tenant_id() AND c.user_id = identity.current_user_id()
        RETURNING c.id
    )
    SELECT EXISTS (SELECT 1 FROM deleted)
$$;

CREATE VIEW audit.sanitized_events WITH (security_barrier = true) AS
SELECT id, tenant_id, actor_user_id, actor_type, event_type, resource_type, resource_id,
       outcome, correlation_id, created_at
FROM audit.events;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA identity, infra, integrations, knowledge, agent FROM PUBLIC;

GRANT CREATE ON SCHEMA identity TO contextops_identity_definer, contextops_retention_definer;
GRANT CREATE ON SCHEMA infra TO contextops_job_definer;
GRANT CREATE ON SCHEMA integrations TO contextops_retention_definer;
GRANT CREATE ON SCHEMA knowledge, agent TO contextops_lifecycle_definer;
GRANT CREATE ON SCHEMA audit TO contextops_audit_reader;

ALTER FUNCTION identity.current_identity() OWNER TO contextops_identity_definer;
ALTER FUNCTION identity.lookup_login_user(text, text) OWNER TO contextops_identity_definer;
ALTER FUNCTION identity.resolve_session(bytea) OWNER TO contextops_identity_definer;
ALTER FUNCTION identity.bootstrap_admin(text, text, text, text, text) OWNER TO contextops_identity_definer;
ALTER FUNCTION infra.lookup_job_owner(uuid) OWNER TO contextops_job_definer;
ALTER FUNCTION identity.purge_expired_sessions() OWNER TO contextops_retention_definer;
ALTER FUNCTION integrations.purge_expired_oauth_states() OWNER TO contextops_retention_definer;
ALTER FUNCTION integrations.purge_expired_grants() OWNER TO contextops_retention_definer;
ALTER FUNCTION knowledge.soft_delete_document(uuid) OWNER TO contextops_lifecycle_definer;
ALTER FUNCTION agent.soft_delete_conversation(uuid) OWNER TO contextops_lifecycle_definer;
ALTER VIEW audit.sanitized_events OWNER TO contextops_audit_reader;

REVOKE CREATE ON SCHEMA identity FROM contextops_identity_definer, contextops_retention_definer;
REVOKE CREATE ON SCHEMA infra FROM contextops_job_definer;
REVOKE CREATE ON SCHEMA integrations FROM contextops_retention_definer;
REVOKE CREATE ON SCHEMA knowledge, agent FROM contextops_lifecycle_definer;
REVOKE CREATE ON SCHEMA audit FROM contextops_audit_reader;
