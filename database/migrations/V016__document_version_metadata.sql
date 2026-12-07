GRANT SELECT (active_version_id) ON knowledge.documents TO contextops_lifecycle_definer;
GRANT SELECT (
    id, tenant_id, document_id, version_number, status, page_count, chunk_count,
    embedding_model, error_code, created_at, indexed_at
) ON knowledge.document_versions TO contextops_lifecycle_definer;

CREATE POLICY versions_metadata_read ON knowledge.document_versions FOR SELECT
    TO contextops_lifecycle_definer
    USING (
        tenant_id = (SELECT identity.current_tenant_id())
        AND EXISTS (
            SELECT 1 FROM knowledge.documents AS d
            WHERE (d.tenant_id, d.id) = (document_versions.tenant_id, document_versions.document_id)
              AND d.deleted_at IS NULL
              AND (d.visibility = 'COMPANY' OR d.owner_user_id = (SELECT identity.current_user_id()))
        )
    );

CREATE FUNCTION knowledge.list_document_version_metadata(
    target_document_id uuid, page_limit integer, before_version_number integer
)
RETURNS TABLE (
    id uuid, tenant_id uuid, document_id uuid, version_number integer,
    status varchar, is_active boolean, page_count integer, chunk_count integer,
    embedding_model varchar, error_code varchar, created_at timestamptz, indexed_at timestamptz
)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
    SELECT v.id, v.tenant_id, v.document_id, v.version_number,
           v.status, ((d.active_version_id IS NOT DISTINCT FROM v.id) AND v.status = 'READY'),
           v.page_count, v.chunk_count, v.embedding_model, v.error_code, v.created_at, v.indexed_at
    FROM knowledge.document_versions AS v
    JOIN knowledge.documents AS d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
    WHERE v.tenant_id = (SELECT identity.current_tenant_id())
      AND v.document_id = target_document_id
      AND (before_version_number IS NULL OR v.version_number < before_version_number)
    ORDER BY v.version_number DESC
    LIMIT CASE WHEN page_limit BETWEEN 1 AND 101 THEN page_limit ELSE 0 END
$$;

REVOKE ALL ON FUNCTION knowledge.list_document_version_metadata(uuid, integer, integer) FROM PUBLIC;
GRANT CREATE ON SCHEMA knowledge TO contextops_lifecycle_definer;
ALTER FUNCTION knowledge.list_document_version_metadata(uuid, integer, integer)
    OWNER TO contextops_lifecycle_definer;
REVOKE CREATE ON SCHEMA knowledge FROM contextops_lifecycle_definer;

SET LOCAL ROLE contextops_lifecycle_definer;
GRANT EXECUTE ON FUNCTION knowledge.list_document_version_metadata(uuid, integer, integer)
    TO contextops_app;
RESET ROLE;
