CREATE TABLE infra.jobs (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID,
    owner_user_id UUID,
    job_type VARCHAR(50) NOT NULL,
    resource_id UUID,
    queue_name VARCHAR(30) NOT NULL,
    deduplication_key TEXT NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'PENDING',
    priority SMALLINT NOT NULL DEFAULT 0,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    claim_token UUID,
    available_at TIMESTAMPTZ NOT NULL,
    lease_expires_at TIMESTAMPTZ,
    last_heartbeat_at TIMESTAMPTZ,
    last_error_code VARCHAR(100),
    correlation_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    queued_at TIMESTAMPTZ,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_jobs PRIMARY KEY (id),
    CONSTRAINT fk_jobs_tenant FOREIGN KEY (tenant_id) REFERENCES identity.tenants (id),
    CONSTRAINT fk_jobs_owner FOREIGN KEY (tenant_id, owner_user_id) REFERENCES identity.users (tenant_id, id),
    CONSTRAINT uq_jobs_deduplication_key UNIQUE (deduplication_key),
    CONSTRAINT uq_jobs_tenant_id UNIQUE (tenant_id, id),
    CONSTRAINT ck_jobs_queue_type CHECK (
        (queue_name = 'ingestion' AND job_type IN ('DOCUMENT_INGESTION', 'DOCUMENT_REINDEX'))
        OR (queue_name = 'interactive' AND job_type IN (
            'KNOWLEDGE_EXECUTION', 'AGENT_EXECUTION', 'AGENT_RESUME', 'AGENT_CONTINUATION'
        ))
        OR (queue_name = 'actions' AND job_type IN ('ACTION_EXECUTION', 'ACTION_RECONCILIATION'))
        OR (queue_name = 'maintenance' AND job_type IN (
            'DOCUMENT_CLEANUP', 'CONVERSATION_CLEANUP', 'SYSTEM_MAINTENANCE'
        ))
    ),
    CONSTRAINT ck_jobs_ownership CHECK (
        (owner_user_id IS NULL OR tenant_id IS NOT NULL)
        AND (job_type = 'SYSTEM_MAINTENANCE' OR (
            tenant_id IS NOT NULL AND owner_user_id IS NOT NULL AND resource_id IS NOT NULL
        ))
    ),
    CONSTRAINT ck_jobs_status CHECK (
        status IN ('PENDING', 'QUEUED', 'RUNNING', 'RETRY_WAIT', 'SUCCEEDED', 'FAILED', 'CANCELLED')
    ),
    CONSTRAINT ck_jobs_attempts CHECK (max_attempts > 0 AND attempt_count BETWEEN 0 AND max_attempts),
    CONSTRAINT ck_jobs_lease CHECK (
        (claim_token IS NULL) = (lease_expires_at IS NULL)
        AND (status <> 'RUNNING' OR claim_token IS NOT NULL)
    )
);

CREATE TABLE infra.outbox_events (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID,
    job_id UUID NOT NULL,
    event_type VARCHAR(80) NOT NULL,
    aggregate_type VARCHAR(50) NOT NULL,
    aggregate_id UUID NOT NULL,
    payload JSONB NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    claim_token UUID,
    lease_expires_at TIMESTAMPTZ,
    available_at TIMESTAMPTZ NOT NULL,
    last_error_code VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at TIMESTAMPTZ,
    CONSTRAINT pk_outbox_events PRIMARY KEY (id),
    CONSTRAINT fk_outbox_events_job FOREIGN KEY (job_id) REFERENCES infra.jobs (id),
    CONSTRAINT fk_outbox_events_tenant_job FOREIGN KEY (tenant_id, job_id) REFERENCES infra.jobs (tenant_id, id),
    CONSTRAINT ck_outbox_events_payload CHECK ((
        jsonb_typeof(payload) = 'object'
        AND jsonb_typeof(payload -> 'schema_version') = 'number'
        AND payload ->> 'schema_version' ~ '^[1-9][0-9]*$'
        AND payload -> 'job_id' = to_jsonb(job_id)
        AND payload - ARRAY['schema_version', 'job_id'] = '{}'::jsonb
    ) IS TRUE),
    CONSTRAINT ck_outbox_events_status CHECK (status IN ('PENDING', 'PUBLISHING', 'PUBLISHED', 'FAILED')),
    CONSTRAINT ck_outbox_events_attempts CHECK (attempt_count >= 0),
    CONSTRAINT ck_outbox_events_lease CHECK (
        (claim_token IS NULL) = (lease_expires_at IS NULL)
        AND (status <> 'PUBLISHING' OR claim_token IS NOT NULL)
    ),
    CONSTRAINT ck_outbox_events_published_at CHECK (status <> 'PUBLISHED' OR published_at IS NOT NULL)
);

-- Job ownership is fixed at creation, including the distinction between global and tenant jobs.
CREATE FUNCTION infra.prevent_job_tenant_change() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
        RAISE EXCEPTION 'Job tenant cannot change' USING ERRCODE = '23514', CONSTRAINT = 'ck_jobs_tenant_immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_jobs_tenant_immutable
    BEFORE UPDATE OF tenant_id ON infra.jobs
    FOR EACH ROW EXECUTE FUNCTION infra.prevent_job_tenant_change();

-- MATCH SIMPLE skips the composite FK for a nullable tenant. Handle that branch explicitly.
CREATE FUNCTION infra.check_global_outbox_job() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM infra.jobs AS job WHERE job.id = NEW.job_id AND job.tenant_id IS NULL
    ) THEN
        RAISE EXCEPTION 'A global outbox event requires a global job'
            USING ERRCODE = '23503', CONSTRAINT = 'fk_outbox_events_tenant_job';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_outbox_events_global_job
    AFTER INSERT OR UPDATE ON infra.outbox_events
    FOR EACH ROW WHEN (NEW.tenant_id IS NULL)
    EXECUTE FUNCTION infra.check_global_outbox_job();
