#!/bin/sh
set -eu

role_psql() (
    identity_role=$1
    shift
    case "$identity_role" in
        admin) ;;
        app) export PGPASSWORD=$CONTEXTOPS_APP_PASSWORD PGUSER=contextops_app ;;
        worker) export PGPASSWORD=$CONTEXTOPS_WORKER_PASSWORD PGUSER=contextops_worker ;;
        maintenance) export PGPASSWORD=$CONTEXTOPS_MAINTENANCE_PASSWORD PGUSER=contextops_maintenance ;;
        *) exit 1 ;;
    esac
    psql -X -w -q -v ON_ERROR_STOP=1 -v VERBOSITY=terse "$@"
)

# This script is called only by the disposable Compose harness.
role_psql admin <<'SQL'
DO $$
BEGIN
    IF (SELECT count(*) FROM pg_namespace
        WHERE nspname IN ('identity','knowledge','agent','integrations','actions','infra','audit','checkpoints','flyway_history')
          AND pg_get_userbyid(nspowner) = 'contextops_migrator') <> 9 THEN
        RAISE EXCEPTION 'Unexpected schema ownership';
    END IF;
    IF (SELECT count(*) FROM pg_policies
        WHERE schemaname IN ('identity','knowledge','agent','integrations','actions','infra','audit','checkpoints')) <> 103 THEN
        RAISE EXCEPTION 'Unexpected application policy count';
    END IF;
    IF (SELECT count(*) FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('identity','knowledge','agent','integrations','actions','infra','audit','checkpoints')
          AND c.relkind = 'r' AND c.relname <> 'checkpoint_migrations'
          AND c.relrowsecurity AND c.relforcerowsecurity) <> 27 THEN
        RAISE EXCEPTION 'Unexpected ENABLE/FORCE RLS table coverage';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_roles AS r
        WHERE r.rolname IN ('contextops_app', 'contextops_worker', 'contextops_maintenance', 'contextops_dispatcher')
          AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication
               OR pg_has_role(r.rolname, 'contextops_migrator', 'SET')
               OR pg_has_role(r.rolname, 'contextops_admin', 'SET')
               OR has_database_privilege(r.rolname, current_database(), 'CREATE'))
    ) THEN RAISE EXCEPTION 'A runtime role has elevated privileges'; END IF;
    IF (SELECT count(*) FROM pg_policies
        WHERE schemaname = 'infra' AND roles = ARRAY['contextops_dispatcher']::name[]
          AND (tablename, policyname, cmd) IN (
              ('jobs', 'jobs_ingestion_dispatcher_read', 'SELECT'),
              ('jobs', 'jobs_ingestion_dispatcher_queue', 'UPDATE'),
              ('outbox_events', 'outbox_ingestion_dispatcher', 'ALL'),
              ('jobs', 'knowledge_dispatch_read', 'SELECT'),
              ('jobs', 'knowledge_dispatch_queue', 'UPDATE'),
              ('outbox_events', 'knowledge_dispatch_events', 'ALL')
          )) <> 6
       OR has_schema_privilege('contextops_dispatcher', 'agent', 'USAGE')
       OR has_schema_privilege('contextops_dispatcher', 'knowledge', 'USAGE')
       OR has_column_privilege('contextops_dispatcher', 'infra.jobs', 'resource_id', 'SELECT')
       OR has_column_privilege('contextops_dispatcher', 'infra.jobs', 'claim_token', 'UPDATE')
       OR NOT has_column_privilege('contextops_dispatcher', 'infra.outbox_events', 'published_at', 'UPDATE')
    THEN RAISE EXCEPTION 'Unexpected dispatcher policies or privileges'; END IF;
    IF (SELECT count(*) FROM pg_policies
        WHERE roles = ARRAY['contextops_lifecycle_definer']::name[]
          AND (schemaname, tablename, policyname, cmd) IN (
              ('agent','executions','execution_owner_lifecycle','ALL'),
              ('agent','execution_events','cancellation_event','INSERT'),
              ('actions','actions','action_owner_lifecycle','ALL'),
              ('actions','action_attempts','attempt_owner_lifecycle','ALL'),
              ('infra','jobs','knowledge_job_lifecycle','ALL')
          )) <> 5
       OR NOT has_function_privilege('contextops_worker','infra.expired_knowledge_jobs(uuid)','EXECUTE')
       OR NOT has_function_privilege('contextops_worker','agent.lock_answer_sources(uuid[])','EXECUTE')
       OR has_function_privilege('contextops_app','infra.expired_knowledge_jobs(uuid)','EXECUTE')
       OR has_function_privilege('contextops_app','agent.lock_answer_sources(uuid[])','EXECUTE')
       OR NOT has_function_privilege('contextops_app','agent.cancel_owned_work(uuid,uuid)','EXECUTE')
       OR has_function_privilege('contextops_worker','agent.cancel_owned_work(uuid,uuid)','EXECUTE')
    THEN RAISE EXCEPTION 'Unexpected knowledge lifecycle policies or privileges'; END IF;
    IF EXISTS (
        SELECT 1 FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) AS acl
        WHERE n.nspname IN ('identity','knowledge','agent','integrations','infra','public')
          AND acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
    ) THEN RAISE EXCEPTION 'PUBLIC can execute an application or vector function'; END IF;
    IF (SELECT count(*) FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace
        WHERE n.nspname = 'identity' AND p.prosecdef AND p.proconfig = ARRAY['search_path=pg_catalog']
          AND ((p.proname IN ('lock_employee_lifecycle', 'lock_active_dispatch_owner')
                AND pg_get_userbyid(p.proowner) = 'contextops_identity_definer')
               OR (p.proname IN ('revoke_employee_sessions', 'invalidate_deactivated_employee_work')
                   AND pg_get_userbyid(p.proowner) = 'contextops_lifecycle_definer'))) <> 4
       OR NOT has_function_privilege('contextops_worker', 'identity.lock_active_dispatch_owner()', 'EXECUTE')
       OR has_function_privilege('contextops_app', 'identity.lock_active_dispatch_owner()', 'EXECUTE')
       OR has_function_privilege('contextops_worker', 'identity.invalidate_deactivated_employee_work(uuid)', 'EXECUTE')
       OR NOT has_function_privilege('contextops_app', 'identity.invalidate_deactivated_employee_work(uuid)', 'EXECUTE')
    THEN RAISE EXCEPTION 'Unexpected employee lifecycle function privileges'; END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_proc AS p
        WHERE p.oid = 'knowledge.list_document_version_metadata(uuid, integer, integer)'::regprocedure
          AND p.prosecdef AND p.proconfig = ARRAY['search_path=pg_catalog']
          AND pg_get_userbyid(p.proowner) = 'contextops_lifecycle_definer'
    ) OR NOT has_function_privilege('contextops_app',
         'knowledge.list_document_version_metadata(uuid, integer, integer)', 'EXECUTE')
      OR has_function_privilege('contextops_worker',
         'knowledge.list_document_version_metadata(uuid, integer, integer)', 'EXECUTE')
      OR has_function_privilege('contextops_maintenance',
         'knowledge.list_document_version_metadata(uuid, integer, integer)', 'EXECUTE')
      OR has_column_privilege('contextops_lifecycle_definer', 'knowledge.document_versions', 'ingestion_config', 'SELECT')
      OR has_column_privilege('contextops_lifecycle_definer', 'knowledge.document_versions', 'checksum', 'SELECT')
    THEN RAISE EXCEPTION 'Unexpected version metadata function privileges'; END IF;
    IF NOT has_function_privilege('contextops_app',
         'knowledge.document_download_source(uuid, uuid)', 'EXECUTE')
       OR has_function_privilege('contextops_worker',
         'knowledge.document_download_source(uuid, uuid)', 'EXECUTE')
       OR has_function_privilege('contextops_app',
         'knowledge.retry_document_version(uuid, uuid)', 'EXECUTE') IS FALSE
       OR has_function_privilege('contextops_worker',
         'knowledge.retry_document_version(uuid, uuid)', 'EXECUTE')
       OR has_column_privilege('contextops_app', 'knowledge.document_versions', 'status', 'UPDATE')
       OR has_column_privilege('contextops_app', 'infra.jobs', 'status', 'UPDATE')
    THEN RAISE EXCEPTION 'Unexpected document lifecycle privileges'; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'knowledge'
        AND tablename = 'document_chunks' AND policyname = 'chunks_retrieval_read' AND cmd = 'SELECT')
        OR NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'knowledge'
        AND tablename = 'document_chunks' AND policyname = 'document_chunks_staged_insert'
        AND cmd = 'INSERT' AND with_check IS NOT NULL) THEN
        RAISE EXCEPTION 'Missing expected retrieval and staging policies';
    END IF;
END $$;
SQL

role_psql maintenance <<'SQL'
BEGIN;
DO $$
BEGIN
    IF (SELECT count(*) FROM identity.bootstrap_admin(
        'Disposable bootstrap', 'disposable-bootstrap', 'bootstrap@example.invalid', 'Fixture',
        '$argon2id$synthetic-fixture')) <> 1 THEN
        RAISE EXCEPTION 'Empty database bootstrap failed';
    END IF;
    IF EXISTS (SELECT 1 FROM identity.bootstrap_admin('Repeated', 'repeat', 'repeat@example.invalid',
                                                     'Fixture', '$argon2id$synthetic-fixture')) THEN
        RAISE EXCEPTION 'Repeated bootstrap created another admin';
    END IF;
END $$;
ROLLBACK;
SQL

role_psql admin -f /verification/seed_security_disposable.sql
role_psql app -f /verification/verify_security_app.sql
echo 'App context, retrieval, ownership, pre-authentication and audit probes passed'

role_psql worker <<'SQL'
BEGIN;
DO $$
BEGIN
    IF (SELECT count(*) FROM infra.jobs) <> 1
        OR NOT EXISTS (SELECT 1 FROM infra.jobs WHERE id = '00000000-0000-0000-0000-000000000611')
        OR (SELECT owner_user_id FROM infra.lookup_job_owner('00000000-0000-0000-0000-000000000610')) IS DISTINCT FROM '00000000-0000-0000-0000-000000000012'::uuid
        OR (SELECT count(*) FROM infra.lookup_job_owner('00000000-0000-0000-0000-000000000611')) <> 1 THEN
        RAISE EXCEPTION 'Global jobs or narrow job-owner lookup failed';
    END IF;
    UPDATE infra.jobs SET status = 'RUNNING', attempt_count = 1,
        claim_token = gen_random_uuid(), lease_expires_at = now() + interval '1 minute'
    WHERE id = '00000000-0000-0000-0000-000000000611';
    IF NOT FOUND THEN RAISE EXCEPTION 'Worker could not update global job'; END IF;
    INSERT INTO infra.outbox_events (job_id, event_type, aggregate_type, aggregate_id, payload, available_at)
    VALUES ('00000000-0000-0000-0000-000000000611', 'job.queued', 'job', '00000000-0000-0000-0000-000000000611',
            jsonb_build_object('schema_version', 1, 'job_id', '00000000-0000-0000-0000-000000000611'::uuid), now());
    PERFORM set_config('app.tenant_id', '00000000-0000-0000-0000-000000000001', true);
    PERFORM set_config('app.user_id', '00000000-0000-0000-0000-000000000012', true);
    IF (SELECT count(*) FROM infra.jobs) <> 2
        OR (SELECT count(*) FROM knowledge.document_chunks WHERE document_version_id = '00000000-0000-0000-0000-000000000206') <> 1
        OR (SELECT count(*) FROM integrations.credentials) <> 1
        OR EXISTS (SELECT 1 FROM knowledge.document_chunks WHERE document_version_id = '00000000-0000-0000-0000-000000000207') THEN
        RAISE EXCEPTION 'Worker staging or scoped credential access failed';
    END IF;
    INSERT INTO knowledge.document_chunks (tenant_id, document_id, document_version_id, position, content,
        section_path, section_heading, page_references, token_count, embedding_input_token_count, content_hash, embedding)
    SELECT tenant_id, document_id, document_version_id, 1, content, section_path, section_heading, page_references,
        token_count, embedding_input_token_count, content_hash, array_fill(1::real, ARRAY[384])::public.vector
    FROM knowledge.document_chunks WHERE document_version_id = '00000000-0000-0000-0000-000000000206' AND position = 0;
    IF NOT FOUND THEN RAISE EXCEPTION 'Worker could not insert staged chunk'; END IF;
    DELETE FROM knowledge.document_chunks WHERE document_version_id = '00000000-0000-0000-0000-000000000206' AND position = 1;
    IF NOT FOUND THEN RAISE EXCEPTION 'Worker could not delete staged chunk'; END IF;
    DELETE FROM knowledge.document_chunks WHERE document_version_id = '00000000-0000-0000-0000-000000000202';
    IF FOUND THEN RAISE EXCEPTION 'Worker could delete active chunk'; END IF;
    BEGIN
        PERFORM count(*) FROM checkpoints.checkpoints;
        RAISE EXCEPTION 'Worker could read checkpoints';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
END $$;
ROLLBACK;
SQL
echo 'Worker scoped ingestion, credentials, jobs and global outbox probes passed'

role_psql maintenance <<'SQL'
BEGIN;
DO $$
DECLARE
    forbidden_query text;
BEGIN
    IF identity.purge_expired_sessions() <> 0 THEN
        RAISE EXCEPTION 'Session still referenced by OAuth should be retained';
    END IF;
    IF integrations.purge_expired_oauth_states() <> 1
        OR identity.purge_expired_sessions() <> 1
        OR integrations.purge_expired_grants() <> 1
        OR identity.purge_expired_sessions() <> 0 THEN
        RAISE EXCEPTION 'Maintenance expiry operations were incorrect';
    END IF;
    FOREACH forbidden_query IN ARRAY ARRAY[
        'SELECT * FROM infra.jobs', 'SELECT * FROM integrations.credentials', 'SELECT * FROM identity.sessions',
        'SELECT * FROM checkpoints.checkpoints', 'UPDATE audit.events SET metadata = ''{}''',
        'SET ROLE contextops_retention_definer', 'SELECT identity.lookup_login_user(NULL,NULL)'
    ] LOOP
        BEGIN
            EXECUTE forbidden_query;
            RAISE EXCEPTION 'Expected maintenance permission denial for %', forbidden_query;
        EXCEPTION WHEN insufficient_privilege THEN NULL;
        END;
    END LOOP;
END $$;
ROLLBACK;
SQL
echo 'Maintenance bootstrap, bounded expiry and read denial probes passed'
