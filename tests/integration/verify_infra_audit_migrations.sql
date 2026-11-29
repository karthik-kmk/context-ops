\set ON_ERROR_STOP on
\set VERBOSITY terse

BEGIN;

DO $$
DECLARE
    tenant UUID;
    other_tenant UUID;
    owner_id UUID;
    tenant_job UUID;
    global_job UUID;
    tenant_event UUID;
    global_event UUID;
    audit_event UUID;
    probe RECORD;
    rejected_constraint TEXT;
BEGIN
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Infrastructure fixture', 'infra-' || gen_random_uuid()) RETURNING id INTO tenant;
    INSERT INTO identity.tenants (name, slug)
    VALUES ('Other tenant', 'infra-' || gen_random_uuid()) RETURNING id INTO other_tenant;
    INSERT INTO identity.users (tenant_id, email, full_name, password_hash)
    VALUES (tenant, 'infra@example.invalid', 'Fixture owner', 'synthetic-fixture') RETURNING id INTO owner_id;
    INSERT INTO infra.jobs (
        tenant_id, owner_user_id, resource_id, job_type, queue_name, deduplication_key,
        max_attempts, available_at, correlation_id
    ) VALUES (
        tenant, owner_id, gen_random_uuid(), 'DOCUMENT_INGESTION', 'ingestion',
        'fixture-' || gen_random_uuid(), 2, now(), gen_random_uuid()
    ) RETURNING id INTO tenant_job;
    INSERT INTO infra.jobs (job_type, queue_name, deduplication_key, max_attempts, available_at, correlation_id)
    VALUES ('SYSTEM_MAINTENANCE', 'maintenance', 'fixture-' || gen_random_uuid(), 2, now(), gen_random_uuid())
    RETURNING id INTO global_job;
    INSERT INTO infra.outbox_events (
        tenant_id, job_id, event_type, aggregate_type, aggregate_id, payload, available_at
    ) VALUES (
        tenant, tenant_job, 'job.queued', 'job', tenant_job,
        jsonb_build_object('schema_version', 1, 'job_id', tenant_job), now()
    ) RETURNING id INTO tenant_event;
    INSERT INTO infra.outbox_events (job_id, event_type, aggregate_type, aggregate_id, payload, available_at)
    VALUES (global_job, 'job.queued', 'job', global_job,
            jsonb_build_object('schema_version', 1, 'job_id', global_job), now()) RETURNING id INTO global_event;
    INSERT INTO audit.events (
        tenant_id, actor_user_id, actor_type, event_type, resource_type, resource_id, outcome, metadata, correlation_id
    ) VALUES (
        tenant, owner_id, 'USER', 'fixture.created', 'job', tenant_job, 'SUCCESS', '{}'::jsonb, gen_random_uuid()
    ) RETURNING id INTO audit_event;
    INSERT INTO audit.events (actor_type, event_type, resource_type, outcome, metadata, correlation_id)
    VALUES ('SYSTEM', 'fixture.checked', 'job', 'SUCCESS', '{}'::jsonb, gen_random_uuid());

    FOR probe IN
        SELECT * FROM (VALUES
            ('uq_jobs_deduplication_key', 'INSERT INTO infra.jobs (job_type, queue_name, deduplication_key, max_attempts, available_at, correlation_id) SELECT job_type, queue_name, deduplication_key, max_attempts, available_at, correlation_id FROM infra.jobs WHERE id = $2'),
            ('ck_jobs_status', 'UPDATE infra.jobs SET status = ''INVALID'' WHERE id = $1'),
            ('ck_jobs_queue_type', 'UPDATE infra.jobs SET queue_name = ''actions'' WHERE id = $1'),
            ('ck_jobs_ownership', 'UPDATE infra.jobs SET owner_user_id = NULL WHERE id = $1'),
            ('fk_jobs_owner', 'INSERT INTO infra.jobs (tenant_id, owner_user_id, resource_id, job_type, queue_name, deduplication_key, max_attempts, available_at, correlation_id) SELECT $6, owner_user_id, resource_id, job_type, queue_name, deduplication_key || ''-other'', max_attempts, available_at, correlation_id FROM infra.jobs WHERE id = $1'),
            ('ck_jobs_tenant_immutable', 'UPDATE infra.jobs SET tenant_id = $6 WHERE id = $2'),
            ('ck_jobs_attempts', 'UPDATE infra.jobs SET attempt_count = 3 WHERE id = $1'),
            ('ck_jobs_lease', 'UPDATE infra.jobs SET status = ''RUNNING'' WHERE id = $1'),
            ('ck_jobs_lease', 'UPDATE infra.jobs SET claim_token = gen_random_uuid() WHERE id = $1'),
            ('fk_outbox_events_tenant_job', 'UPDATE infra.outbox_events SET tenant_id = $6 WHERE id = $3'),
            ('fk_outbox_events_tenant_job', 'UPDATE infra.outbox_events SET tenant_id = NULL WHERE id = $3'),
            ('fk_outbox_events_tenant_job', 'UPDATE infra.outbox_events SET tenant_id = $6 WHERE id = $4'),
            ('ck_outbox_events_status', 'UPDATE infra.outbox_events SET status = ''INVALID'' WHERE id = $3'),
            ('ck_outbox_events_payload', 'UPDATE infra.outbox_events SET payload = payload || ''{"unexpected":true}''::jsonb WHERE id = $3'),
            ('ck_outbox_events_payload', 'UPDATE infra.outbox_events SET payload = jsonb_build_object(''schema_version'', 1, ''job_id'', $2) WHERE id = $3'),
            ('ck_outbox_events_attempts', 'UPDATE infra.outbox_events SET attempt_count = -1 WHERE id = $3'),
            ('ck_outbox_events_lease', 'UPDATE infra.outbox_events SET status = ''PUBLISHING'' WHERE id = $3'),
            ('ck_outbox_events_published_at', 'UPDATE infra.outbox_events SET status = ''PUBLISHED'' WHERE id = $3'),
            ('fk_audit_events_actor', 'UPDATE audit.events SET tenant_id = $6 WHERE id = $5'),
            ('ck_audit_events_actor_ownership', 'UPDATE audit.events SET tenant_id = NULL WHERE id = $5'),
            ('ck_audit_events_actor_type', 'UPDATE audit.events SET actor_type = ''INVALID'' WHERE id = $5'),
            ('ck_audit_events_outcome', 'UPDATE audit.events SET outcome = ''INVALID'' WHERE id = $5'),
            ('ck_audit_events_metadata', 'UPDATE audit.events SET metadata = ''[]''::jsonb WHERE id = $5')
        ) AS cases (constraint_name, statement)
    LOOP
        BEGIN
            EXECUTE probe.statement USING tenant_job, global_job, tenant_event, global_event, audit_event, other_tenant;
            RAISE EXCEPTION 'Expected constraint % to reject the probe', probe.constraint_name;
        EXCEPTION WHEN integrity_constraint_violation THEN
            GET STACKED DIAGNOSTICS rejected_constraint = CONSTRAINT_NAME;
            IF rejected_constraint IS DISTINCT FROM probe.constraint_name THEN
                RAISE EXCEPTION 'Expected constraint %, got %', probe.constraint_name, rejected_constraint;
            END IF;
        END;
    END LOOP;

    UPDATE infra.jobs SET status = 'RUNNING', attempt_count = 1,
        claim_token = gen_random_uuid(), lease_expires_at = now() + interval '60 seconds'
    WHERE id = tenant_job;
    UPDATE infra.jobs SET status = 'RETRY_WAIT', available_at = now() + interval '10 seconds',
        claim_token = NULL, lease_expires_at = NULL WHERE id = tenant_job;
    UPDATE infra.outbox_events SET status = 'PUBLISHING', attempt_count = 1,
        claim_token = gen_random_uuid(), lease_expires_at = now() + interval '30 seconds'
    WHERE id = tenant_event;
    UPDATE infra.outbox_events SET status = 'PUBLISHED', published_at = now(),
        claim_token = NULL, lease_expires_at = NULL WHERE id = tenant_event;
END $$;

ROLLBACK;
