ALTER TABLE knowledge.document_versions ADD COLUMN ingestion_generation integer NOT NULL DEFAULT 1
    CHECK (ingestion_generation > 0);

CREATE TABLE knowledge.document_lifecycle_requests (
    tenant_id uuid NOT NULL,
    owner_user_id uuid NOT NULL,
    operation varchar(10) NOT NULL CHECK (operation IN ('retry', 'reindex')),
    key_hash bytea NOT NULL CHECK (octet_length(key_hash) = 32),
    document_id uuid NOT NULL,
    version_id uuid NOT NULL,
    version_number integer NOT NULL CHECK (version_number > 0),
    PRIMARY KEY (tenant_id, owner_user_id, operation, key_hash),
    FOREIGN KEY (tenant_id, owner_user_id) REFERENCES identity.users (tenant_id, id),
    FOREIGN KEY (tenant_id, document_id, version_id)
        REFERENCES knowledge.document_versions (tenant_id, document_id, id)
);
ALTER TABLE knowledge.document_lifecycle_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE knowledge.document_lifecycle_requests FORCE ROW LEVEL SECURITY;
CREATE POLICY document_lifecycle_requests_read ON knowledge.document_lifecycle_requests
    FOR SELECT TO contextops_app USING (
        tenant_id = (SELECT identity.current_tenant_id())
        AND owner_user_id = (SELECT identity.current_user_id())
    );
CREATE POLICY document_lifecycle_requests_insert ON knowledge.document_lifecycle_requests
    FOR INSERT TO contextops_app WITH CHECK (
        tenant_id = (SELECT identity.current_tenant_id())
        AND owner_user_id = (SELECT identity.current_user_id())
        AND EXISTS (
            SELECT 1 FROM knowledge.documents AS d
            WHERE (d.tenant_id, d.id) = (document_lifecycle_requests.tenant_id, document_lifecycle_requests.document_id)
              AND d.deleted_at IS NULL
              AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
                OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
        )
    );
REVOKE ALL ON knowledge.document_lifecycle_requests FROM PUBLIC;
GRANT SELECT, INSERT ON knowledge.document_lifecycle_requests TO contextops_app;

GRANT SELECT (original_filename, storage_key, file_size_bytes, ingestion_generation),
      UPDATE (status, ingestion_generation, error_code, processing_started_at, updated_at)
    ON knowledge.document_versions TO contextops_lifecycle_definer;
CREATE POLICY versions_lifecycle_update ON knowledge.document_versions
    FOR UPDATE TO contextops_lifecycle_definer USING (EXISTS (
        SELECT 1 FROM knowledge.documents AS d
        WHERE (d.tenant_id, d.id) = (document_versions.tenant_id, document_versions.document_id)
          AND d.tenant_id = (SELECT identity.current_tenant_id()) AND d.deleted_at IS NULL
          AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
            OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    ));

GRANT USAGE ON SCHEMA infra TO contextops_lifecycle_definer;
GRANT SELECT (id, tenant_id, resource_id, job_type, status), UPDATE (
    status, claim_token, lease_expires_at, completed_at, updated_at
) ON infra.jobs TO contextops_lifecycle_definer;
GRANT SELECT (job_id, tenant_id, status), UPDATE (
    status, claim_token, lease_expires_at, last_error_code
) ON infra.outbox_events TO contextops_lifecycle_definer;
CREATE POLICY jobs_document_lifecycle ON infra.jobs
    FOR ALL TO contextops_lifecycle_definer USING (
        job_type IN ('DOCUMENT_INGESTION', 'DOCUMENT_REINDEX')
        AND EXISTS (
            SELECT 1 FROM knowledge.document_versions AS v
            JOIN knowledge.documents AS d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
            WHERE (v.tenant_id, v.id) = (jobs.tenant_id, jobs.resource_id)
              AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
                OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
        )
    );
CREATE POLICY outbox_document_lifecycle ON infra.outbox_events
    FOR ALL TO contextops_lifecycle_definer USING (EXISTS (
        SELECT 1 FROM infra.jobs AS j
        WHERE (j.tenant_id, j.id) = (outbox_events.tenant_id, outbox_events.job_id)
    ));

CREATE FUNCTION knowledge.document_download_source(target_document uuid, target_version uuid)
RETURNS TABLE (version_id uuid, original_filename varchar, storage_key text, file_size_bytes bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
    SELECT v.id, v.original_filename, v.storage_key, v.file_size_bytes
    FROM knowledge.documents AS d
    JOIN knowledge.document_versions AS v ON (v.tenant_id, v.document_id) = (d.tenant_id, d.id)
    WHERE d.id = target_document AND d.tenant_id = (SELECT identity.current_tenant_id())
      AND d.deleted_at IS NULL
      AND (d.visibility = 'COMPANY' OR d.owner_user_id = (SELECT identity.current_user_id()))
      AND (COALESCE(target_version, d.active_version_id) IS NULL
           OR v.id = COALESCE(target_version, d.active_version_id))
    ORDER BY v.version_number DESC
    LIMIT 1
$$;

CREATE FUNCTION knowledge.retry_document_version(target_document uuid, target_version uuid)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE next_generation integer;
BEGIN
    PERFORM 1 FROM knowledge.documents AS d
    WHERE d.id = target_document AND d.tenant_id = (SELECT identity.current_tenant_id())
      AND d.deleted_at IS NULL
      AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
        OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    UPDATE knowledge.document_versions AS v
    SET status = 'PENDING', ingestion_generation = ingestion_generation + 1,
        error_code = NULL, processing_started_at = NULL, updated_at = statement_timestamp()
    WHERE v.id = target_version AND v.document_id = target_document AND v.status = 'FAILED'
      AND NOT EXISTS (
          SELECT 1 FROM knowledge.document_versions AS other
          WHERE (other.tenant_id, other.document_id) = (v.tenant_id, v.document_id)
            AND (other.version_number > v.version_number OR other.status IN ('PENDING', 'PROCESSING'))
      )
    RETURNING ingestion_generation INTO next_generation;
    RETURN next_generation;
END
$$;

-- Replace the existing function body so every authorized soft delete also fences ingestion.
GRANT CREATE ON SCHEMA knowledge TO contextops_lifecycle_definer;
SET LOCAL ROLE contextops_lifecycle_definer;
CREATE OR REPLACE FUNCTION knowledge.soft_delete_document(document_uuid uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE tenant uuid := identity.current_tenant_id();
BEGIN
    PERFORM 1 FROM knowledge.documents AS d
    WHERE d.id = document_uuid AND d.tenant_id = tenant AND d.deleted_at IS NULL
      AND ((d.visibility = 'PRIVATE' AND d.owner_user_id = (SELECT identity.current_user_id()))
        OR (d.visibility = 'COMPANY' AND (SELECT identity.is_admin())))
    FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;

    UPDATE infra.jobs AS j SET status = 'CANCELLED', claim_token = NULL, lease_expires_at = NULL,
        completed_at = statement_timestamp(), updated_at = statement_timestamp()
    WHERE j.tenant_id = tenant AND j.job_type IN ('DOCUMENT_INGESTION', 'DOCUMENT_REINDEX')
      AND j.status IN ('PENDING', 'QUEUED', 'RUNNING', 'RETRY_WAIT')
      AND EXISTS (SELECT 1 FROM knowledge.document_versions AS v
                  WHERE v.id = j.resource_id AND v.tenant_id = tenant AND v.document_id = document_uuid);
    UPDATE infra.outbox_events AS o SET status = 'FAILED', claim_token = NULL, lease_expires_at = NULL,
        last_error_code = 'DOCUMENT_DELETED'
    WHERE o.tenant_id = tenant AND o.status IN ('PENDING', 'PUBLISHING')
      AND EXISTS (SELECT 1 FROM infra.jobs AS j
                  JOIN knowledge.document_versions AS v ON (v.tenant_id, v.id) = (j.tenant_id, j.resource_id)
                  WHERE (j.tenant_id, j.id) = (o.tenant_id, o.job_id)
                    AND j.status = 'CANCELLED' AND v.document_id = document_uuid);
    UPDATE knowledge.document_versions SET status = 'CANCELLED', updated_at = statement_timestamp()
    WHERE tenant_id = tenant AND document_id = document_uuid AND status IN ('PENDING', 'PROCESSING');
    UPDATE knowledge.documents SET deleted_at = statement_timestamp(), updated_at = statement_timestamp()
    WHERE tenant_id = tenant AND id = document_uuid;
    RETURN true;
END
$$;
RESET ROLE;

REVOKE ALL ON FUNCTION knowledge.document_download_source(uuid, uuid),
    knowledge.retry_document_version(uuid, uuid) FROM PUBLIC;
ALTER FUNCTION knowledge.document_download_source(uuid, uuid) OWNER TO contextops_lifecycle_definer;
ALTER FUNCTION knowledge.retry_document_version(uuid, uuid) OWNER TO contextops_lifecycle_definer;
REVOKE CREATE ON SCHEMA knowledge FROM contextops_lifecycle_definer;
SET LOCAL ROLE contextops_lifecycle_definer;
GRANT EXECUTE ON FUNCTION knowledge.document_download_source(uuid, uuid),
    knowledge.retry_document_version(uuid, uuid) TO contextops_app;
RESET ROLE;
