-- Each logical worker attempt has one publication slot. Broker-loss recovery
-- republishes that slot without adding outbox history.
ALTER TABLE infra.outbox_events ADD COLUMN job_attempt integer NOT NULL DEFAULT 0
    CHECK (job_attempt >= 0);
CREATE UNIQUE INDEX uq_ingestion_outbox_attempt ON infra.outbox_events (job_id, job_attempt)
    WHERE event_type = 'job.requested' AND aggregate_type = 'document_version';

GRANT USAGE ON SCHEMA infra TO contextops_dispatcher;
GRANT SELECT (id, tenant_id, queue_name, status, attempt_count, max_attempts,
              available_at, correlation_id),
      UPDATE (status, queued_at, updated_at) ON infra.jobs TO contextops_dispatcher;
CREATE POLICY jobs_ingestion_dispatcher_read ON infra.jobs FOR SELECT TO contextops_dispatcher
    USING (queue_name = 'ingestion');
CREATE POLICY jobs_ingestion_dispatcher_queue ON infra.jobs FOR UPDATE TO contextops_dispatcher
    USING (queue_name = 'ingestion' AND status IN ('PENDING', 'QUEUED', 'RETRY_WAIT'))
    WITH CHECK (queue_name = 'ingestion' AND status = 'QUEUED');

GRANT SELECT (id, tenant_id, job_id, job_attempt, event_type, aggregate_type, payload,
              status, attempt_count, claim_token, lease_expires_at, available_at, created_at,
              published_at),
      UPDATE (status, attempt_count, claim_token, lease_expires_at, available_at,
              last_error_code, published_at) ON infra.outbox_events TO contextops_dispatcher;
CREATE POLICY outbox_ingestion_dispatcher ON infra.outbox_events TO contextops_dispatcher
    USING (event_type = 'job.requested' AND aggregate_type = 'document_version'
        AND EXISTS (
            SELECT 1 FROM infra.jobs AS j
            WHERE j.id = outbox_events.job_id AND j.tenant_id = outbox_events.tenant_id
                AND j.queue_name = 'ingestion'
        ));

GRANT INSERT (job_attempt) ON infra.outbox_events TO contextops_worker;

-- Recovery can discover expired ingestion IDs without granting an unscoped
-- business read. Transition and identity validation still run in the worker UoW.
GRANT SELECT (lease_expires_at) ON infra.jobs TO contextops_job_definer;
GRANT CREATE ON SCHEMA infra TO contextops_job_definer;
SET LOCAL ROLE contextops_job_definer;
CREATE FUNCTION infra.expired_ingestion_jobs(after_id uuid)
RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
    SELECT j.id FROM infra.jobs AS j
    WHERE j.queue_name = 'ingestion' AND j.status = 'RUNNING'
        AND j.lease_expires_at <= statement_timestamp()
        AND (after_id IS NULL OR j.id > after_id)
    ORDER BY j.id
    LIMIT 50
$$;
REVOKE ALL ON FUNCTION infra.expired_ingestion_jobs(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION infra.expired_ingestion_jobs(uuid) TO contextops_worker;
RESET ROLE;
REVOKE CREATE ON SCHEMA infra FROM contextops_job_definer;
