CREATE TABLE knowledge.document_upload_requests (
    tenant_id UUID NOT NULL,
    owner_user_id UUID NOT NULL,
    key_hash BYTEA NOT NULL CHECK (octet_length(key_hash) = 32),
    fingerprint BYTEA NOT NULL CHECK (octet_length(fingerprint) = 32),
    document_id UUID NOT NULL,
    version_id UUID NOT NULL,
    name VARCHAR(255) NOT NULL,
    visibility VARCHAR(20) NOT NULL CHECK (visibility IN ('COMPANY', 'PRIVATE')),
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, owner_user_id, key_hash),
    UNIQUE (tenant_id, document_id, version_id),
    FOREIGN KEY (tenant_id, owner_user_id) REFERENCES identity.users (tenant_id, id),
    FOREIGN KEY (tenant_id, document_id, version_id)
        REFERENCES knowledge.document_versions (tenant_id, document_id, id)
);

ALTER TABLE knowledge.document_upload_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE knowledge.document_upload_requests FORCE ROW LEVEL SECURITY;

CREATE POLICY document_upload_requests_read ON knowledge.document_upload_requests
    FOR SELECT TO contextops_app
    USING (tenant_id = (SELECT identity.current_tenant_id())
           AND owner_user_id = (SELECT identity.current_user_id()));

CREATE POLICY document_upload_requests_insert ON knowledge.document_upload_requests
    FOR INSERT TO contextops_app
    WITH CHECK (tenant_id = (SELECT identity.current_tenant_id())
        AND owner_user_id = (SELECT identity.current_user_id())
        AND EXISTS (
            SELECT 1 FROM knowledge.documents AS d
            WHERE (d.tenant_id, d.id, d.owner_user_id, d.visibility) =
                  (document_upload_requests.tenant_id, document_upload_requests.document_id,
                   document_upload_requests.owner_user_id, document_upload_requests.visibility)
              AND d.deleted_at IS NULL
        )
    );

REVOKE ALL ON knowledge.document_upload_requests FROM PUBLIC;
GRANT SELECT, INSERT ON knowledge.document_upload_requests TO contextops_app;
