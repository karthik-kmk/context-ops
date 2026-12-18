-- Maintenance receives only opaque storage work and aggregate progress. The
-- non-login definer can inspect identifiers and lifecycle fields, never bodies.
ALTER TABLE actions.action_versions ADD COLUMN redacted_at timestamptz;
ALTER TABLE actions.action_versions ADD CONSTRAINT ck_redacted_payload
    CHECK (redacted_at IS NULL OR payload='{"redacted":true}'::jsonb);

CREATE TABLE infra.source_cleanup (
    storage_key text PRIMARY KEY,
    job_id uuid REFERENCES infra.jobs(id),
    token uuid UNIQUE,
    available_at timestamptz NOT NULL DEFAULT now(),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
    removed_at timestamptz
);
ALTER TABLE infra.source_cleanup ENABLE ROW LEVEL SECURITY;
CREATE INDEX ix_cleanup_available ON infra.source_cleanup(available_at,storage_key)
    WHERE removed_at IS NULL AND attempts<5;
CREATE INDEX ix_cleanup_job ON infra.source_cleanup(job_id) WHERE removed_at IS NULL;
ALTER TABLE infra.source_cleanup FORCE ROW LEVEL SECURITY;
CREATE POLICY cleanup_internal ON infra.source_cleanup TO contextops_retention_definer USING (true);
GRANT SELECT, INSERT, UPDATE ON infra.source_cleanup TO contextops_retention_definer;
GRANT USAGE ON SCHEMA infra TO contextops_maintenance;
GRANT USAGE ON SCHEMA knowledge, infra, agent, actions, audit, checkpoints TO contextops_retention_definer;
GRANT SELECT (id,tenant_id,owner_user_id,deleted_at,visibility) ON knowledge.documents TO contextops_retention_definer;
GRANT SELECT (id,tenant_id,document_id,storage_key) ON knowledge.document_versions TO contextops_retention_definer;
GRANT SELECT (id,tenant_id,document_id), DELETE ON knowledge.document_chunks TO contextops_retention_definer;
GRANT SELECT (id,resource_id,tenant_id,owner_user_id,job_type,status,available_at),
    UPDATE (status,updated_at,completed_at,last_error_code) ON infra.jobs TO contextops_retention_definer;
GRANT SELECT (job_id,status), UPDATE (status,published_at) ON infra.outbox_events TO contextops_retention_definer;
CREATE POLICY cleanup_jobs ON infra.jobs TO contextops_retention_definer
    USING (job_type IN ('DOCUMENT_CLEANUP','DOCUMENT_INGESTION','DOCUMENT_REINDEX'))
    WITH CHECK (job_type='DOCUMENT_CLEANUP' AND status IN ('SUCCEEDED','FAILED'));
CREATE POLICY cleanup_publication ON infra.outbox_events TO contextops_retention_definer
    USING (EXISTS (SELECT FROM infra.jobs j WHERE j.id=job_id AND j.job_type='DOCUMENT_CLEANUP'));
GRANT SELECT (id,user_id,tenant_id,status,completed_at) ON agent.executions TO contextops_retention_definer;
GRANT SELECT (id,execution_id), DELETE ON agent.execution_events TO contextops_retention_definer;
GRANT SELECT (thread_id), DELETE ON checkpoints.checkpoints, checkpoints.checkpoint_blobs,
    checkpoints.checkpoint_writes TO contextops_retention_definer;
GRANT SELECT (id,execution_id,status,completed_at,current_version_id) ON actions.actions TO contextops_retention_definer;
GRANT SELECT (id,action_id,redacted_at), UPDATE (payload,redacted_at), DELETE
    ON actions.action_versions TO contextops_retention_definer;
GRANT SELECT (id,action_id,status), DELETE ON actions.action_attempts TO contextops_retention_definer;
GRANT SELECT (id,action_id), DELETE ON actions.action_approvals TO contextops_retention_definer;
GRANT SELECT (id,resource_id,created_at), DELETE ON audit.events TO contextops_retention_definer;
GRANT SELECT (revoked_at) ON identity.sessions TO contextops_retention_definer;
GRANT SELECT (consumed_at) ON integrations.oauth_states TO contextops_retention_definer;
CREATE POLICY revoked_cleanup ON identity.sessions TO contextops_retention_definer USING (revoked_at IS NOT NULL);
CREATE POLICY consumed_cleanup ON integrations.oauth_states FOR DELETE TO contextops_retention_definer
    USING (consumed_at IS NOT NULL);

DO $$
DECLARE rel regclass;
BEGIN
    FOREACH rel IN ARRAY ARRAY['knowledge.documents','knowledge.document_versions','knowledge.document_chunks',
        'agent.executions','agent.execution_events','actions.actions','actions.action_versions',
        'actions.action_attempts','actions.action_approvals','audit.events','checkpoints.checkpoints',
        'checkpoints.checkpoint_blobs','checkpoints.checkpoint_writes']::regclass[] LOOP
        EXECUTE format('CREATE POLICY retention_internal ON %s TO contextops_retention_definer USING (true)',rel);
    END LOOP;
END $$;

GRANT CREATE ON SCHEMA infra TO contextops_retention_definer;
SET LOCAL ROLE contextops_retention_definer;

-- Serialize publication with orphan retirement. A committed tombstone fences
-- even a late transaction after a cleanup lease has expired. Keys are single-use.
CREATE FUNCTION infra.guard_source() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
BEGIN
    -- Both sides must acquire a fresh snapshot after the advisory lock.
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'source publication requires read committed';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.storage_key, 1301));
    IF EXISTS (SELECT FROM infra.source_cleanup WHERE storage_key=NEW.storage_key) THEN
        RAISE EXCEPTION 'retired document source';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION infra.retire_orphan(candidate text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'orphan retirement requires read committed';
    END IF;
    IF candidate IS NULL OR candidate !~ '^tenants/[0-9a-f-]{36}/documents/[0-9a-f-]{36}/[0-9a-f-]{36}/source[.]pdf$'
        THEN RETURN; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(candidate, 1301));
    INSERT INTO infra.source_cleanup(storage_key)
        SELECT candidate WHERE NOT EXISTS (SELECT FROM knowledge.document_versions WHERE storage_key=candidate)
        ON CONFLICT DO NOTHING;
END $$;

CREATE FUNCTION infra.prepare_cleanup() RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
DECLARE work record; outcome text;
BEGIN
    FOR work IN
        SELECT j.id,d.tenant_id,d.id AS document_id FROM infra.jobs j JOIN knowledge.documents d
          ON (d.tenant_id,d.id)=(j.tenant_id,j.resource_id)
          AND (d.owner_user_id=j.owner_user_id OR d.visibility='COMPANY')
        WHERE j.job_type='DOCUMENT_CLEANUP' AND j.status='PENDING'
          AND j.available_at<=now() AND d.deleted_at<=now()-interval '1 hour'
          AND NOT EXISTS (SELECT FROM knowledge.document_versions v JOIN infra.jobs i
            ON i.tenant_id=v.tenant_id AND i.resource_id=v.id
            WHERE v.document_id=d.id AND i.job_type IN ('DOCUMENT_INGESTION','DOCUMENT_REINDEX')
            AND i.status IN ('PENDING','QUEUED','RUNNING','RETRY_WAIT'))
        ORDER BY j.available_at,j.id LIMIT 10 FOR UPDATE OF j SKIP LOCKED
    LOOP
        INSERT INTO infra.source_cleanup(storage_key,job_id)
            SELECT v.storage_key,work.id FROM knowledge.document_versions v
            WHERE (v.tenant_id,v.document_id)=(work.tenant_id,work.document_id)
              AND v.storage_key='tenants/'||v.tenant_id||'/documents/'||v.document_id||'/'||v.id||'/source.pdf'
              AND NOT EXISTS (SELECT FROM infra.source_cleanup c WHERE c.storage_key=v.storage_key)
            LIMIT 20 ON CONFLICT DO NOTHING;
        DELETE FROM knowledge.document_chunks WHERE id IN (
            SELECT id FROM knowledge.document_chunks
            WHERE (tenant_id,document_id)=(work.tenant_id,work.document_id) LIMIT 200);
        IF EXISTS (SELECT FROM infra.source_cleanup WHERE job_id=work.id AND attempts=5
                   AND removed_at IS NULL AND available_at<=now()) OR EXISTS (
            SELECT FROM knowledge.document_versions v WHERE v.document_id=work.document_id
            AND v.storage_key<>'tenants/'||v.tenant_id||'/documents/'||v.document_id||'/'||v.id||'/source.pdf')
        THEN outcome:='FAILED';
        ELSIF EXISTS (SELECT FROM knowledge.document_chunks WHERE document_id=work.document_id)
            OR EXISTS (SELECT FROM knowledge.document_versions v WHERE v.document_id=work.document_id
                AND NOT EXISTS (SELECT FROM infra.source_cleanup c WHERE c.storage_key=v.storage_key
                    AND c.removed_at IS NOT NULL)) THEN CONTINUE;
        ELSE outcome:='SUCCEEDED';
        END IF;
        UPDATE infra.jobs SET status=outcome,updated_at=now(),completed_at=now(),
            last_error_code=CASE WHEN outcome='FAILED' THEN 'SOURCE_CLEANUP_FAILED' END WHERE id=work.id;
        -- The maintenance poller consumes the existing request directly.
        UPDATE infra.outbox_events SET status='PUBLISHED',published_at=now()
            WHERE job_id=work.id AND status='PENDING';
    END LOOP;
END $$;

CREATE FUNCTION infra.claim_source() RETURNS TABLE(object_key text,fence uuid)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    UPDATE infra.source_cleanup SET token=gen_random_uuid(),attempts=attempts+1,
        available_at=clock_timestamp()+interval '2 minutes'
    WHERE storage_key=(SELECT storage_key FROM infra.source_cleanup
        WHERE removed_at IS NULL AND attempts<5 AND available_at<=now()
        ORDER BY available_at,storage_key LIMIT 1 FOR UPDATE SKIP LOCKED)
    RETURNING storage_key,token
$$;
CREATE FUNCTION infra.finish_source(fence uuid, success boolean) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    UPDATE infra.source_cleanup SET token=NULL,
        removed_at=CASE WHEN success THEN clock_timestamp() END,
        available_at=clock_timestamp()+make_interval(secs=>CASE WHEN attempts=5 THEN 0 ELSE 30*2^attempts END)
    WHERE token=fence AND available_at>clock_timestamp() AND removed_at IS NULL
$$;

CREATE FUNCTION infra.retain_batch() RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
DECLARE eligible uuid[];
BEGIN
    DELETE FROM integrations.oauth_states WHERE id IN (
        SELECT id FROM integrations.oauth_states WHERE consumed_at IS NOT NULL OR expires_at<=now()
        ORDER BY expires_at LIMIT 100);
    DELETE FROM identity.sessions WHERE id IN (
        SELECT s.id FROM identity.sessions s WHERE (s.expires_at<=now() OR s.revoked_at IS NOT NULL)
          AND NOT EXISTS (SELECT FROM integrations.oauth_states o WHERE o.session_id=s.id)
        ORDER BY expires_at LIMIT 100);
    PERFORM integrations.purge_expired_grants();

    DELETE FROM agent.execution_events WHERE id IN (
        SELECT ev.id FROM agent.execution_events ev JOIN agent.executions e ON e.id=ev.execution_id
        WHERE e.status IN ('COMPLETED','FAILED','CANCELLED') AND e.completed_at<=now()-interval '7 days'
        AND NOT EXISTS (SELECT FROM actions.actions a WHERE a.execution_id=e.id
            AND a.status NOT IN ('SUCCEEDED','FAILED','REJECTED','CANCELLED','EXPIRED'))
        LIMIT 500);
    DELETE FROM checkpoints.checkpoint_writes WHERE thread_id IN (
        SELECT e.id::text FROM agent.executions e
        WHERE e.status IN ('COMPLETED','FAILED','CANCELLED') AND e.completed_at<=now()-interval '24 hours'
        AND EXISTS (SELECT FROM checkpoints.checkpoint_writes c WHERE c.thread_id=e.id::text)
        AND NOT EXISTS (SELECT FROM actions.actions a WHERE a.execution_id=e.id
            AND a.status NOT IN ('SUCCEEDED','FAILED','REJECTED','CANCELLED','EXPIRED'))
        LIMIT 10);
    DELETE FROM checkpoints.checkpoint_blobs WHERE thread_id IN (
        SELECT e.id::text FROM agent.executions e
        WHERE e.status IN ('COMPLETED','FAILED','CANCELLED') AND e.completed_at<=now()-interval '24 hours'
        AND EXISTS (SELECT FROM checkpoints.checkpoint_blobs c WHERE c.thread_id=e.id::text)
        AND NOT EXISTS (SELECT FROM actions.actions a WHERE a.execution_id=e.id
            AND a.status NOT IN ('SUCCEEDED','FAILED','REJECTED','CANCELLED','EXPIRED'))
        LIMIT 10);
    DELETE FROM checkpoints.checkpoints WHERE thread_id IN (
        SELECT e.id::text FROM agent.executions e
        WHERE e.status IN ('COMPLETED','FAILED','CANCELLED') AND e.completed_at<=now()-interval '24 hours'
        AND EXISTS (SELECT FROM checkpoints.checkpoints c WHERE c.thread_id=e.id::text)
        AND NOT EXISTS (SELECT FROM actions.actions a WHERE a.execution_id=e.id
            AND a.status NOT IN ('SUCCEEDED','FAILED','REJECTED','CANCELLED','EXPIRED'))
        LIMIT 10);

    -- Keep the current hash and idempotency binding. Never retire an action
    -- which is still needed to resolve a suspended execution or provider result.
    SELECT ARRAY(
        SELECT a.id FROM actions.actions a
        WHERE a.status IN ('SUCCEEDED','FAILED','REJECTED','CANCELLED','EXPIRED')
          AND a.completed_at<=now()-interval '30 days'
          AND NOT EXISTS (SELECT FROM agent.executions e WHERE e.id=a.execution_id
              AND e.status NOT IN ('COMPLETED','FAILED','CANCELLED'))
          AND NOT EXISTS (SELECT FROM actions.action_attempts x WHERE x.action_id=a.id
              AND x.status IN ('PREPARED','DISPATCHING','UNCERTAIN'))
          AND (EXISTS (SELECT FROM actions.action_versions v WHERE v.action_id=a.id AND v.redacted_at IS NULL)
            OR (a.completed_at<=now()-interval '90 days' AND (
                EXISTS (SELECT FROM actions.action_attempts x WHERE x.action_id=a.id)
                OR EXISTS (SELECT FROM actions.action_approvals p WHERE p.action_id=a.id)
                OR EXISTS (SELECT FROM actions.action_versions v WHERE v.action_id=a.id AND v.id<>a.current_version_id))))
        ORDER BY a.completed_at LIMIT 50) INTO eligible;
    UPDATE actions.action_versions SET payload='{"redacted":true}',redacted_at=now()
        WHERE action_id=ANY(eligible) AND redacted_at IS NULL;
    SELECT ARRAY(SELECT id FROM actions.actions WHERE id=ANY(eligible)
        AND completed_at<=now()-interval '90 days') INTO eligible;
    DELETE FROM actions.action_attempts WHERE action_id=ANY(eligible);
    DELETE FROM actions.action_approvals WHERE action_id=ANY(eligible);
    DELETE FROM actions.action_versions v WHERE action_id=ANY(eligible)
        AND NOT EXISTS (SELECT FROM actions.actions a WHERE a.current_version_id=v.id);

    DELETE FROM audit.events WHERE id IN (
        SELECT ev.id FROM audit.events ev WHERE ev.created_at<=now()-interval '90 days'
        AND NOT EXISTS (SELECT FROM actions.actions a WHERE a.id=ev.resource_id
            AND (a.status NOT IN ('SUCCEEDED','FAILED','REJECTED','CANCELLED','EXPIRED')
                OR a.completed_at IS NULL OR a.completed_at>now()-interval '90 days'))
        AND NOT EXISTS (SELECT FROM agent.executions e WHERE e.id=ev.resource_id
            AND e.status NOT IN ('COMPLETED','FAILED','CANCELLED'))
        ORDER BY ev.created_at LIMIT 200);
END $$;

REVOKE ALL ON FUNCTION infra.guard_source(),infra.retire_orphan(text),infra.prepare_cleanup(),
    infra.claim_source(),infra.finish_source(uuid,boolean),infra.retain_batch() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION infra.retire_orphan(text),infra.prepare_cleanup(),infra.claim_source(),
    infra.finish_source(uuid,boolean),infra.retain_batch() TO contextops_maintenance;
GRANT EXECUTE ON FUNCTION infra.guard_source() TO contextops_migrator;
RESET ROLE;
REVOKE CREATE ON SCHEMA infra FROM contextops_retention_definer;
CREATE TRIGGER guard_document_publication BEFORE INSERT OR UPDATE OF storage_key ON knowledge.document_versions
    FOR EACH ROW EXECUTE FUNCTION infra.guard_source();
SET LOCAL ROLE contextops_retention_definer;
REVOKE EXECUTE ON FUNCTION infra.guard_source() FROM contextops_migrator;
RESET ROLE;
