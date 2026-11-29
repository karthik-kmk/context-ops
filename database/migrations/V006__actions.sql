CREATE TABLE actions.actions (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    execution_id UUID,
    connection_id UUID NOT NULL,
    connection_version INTEGER NOT NULL,
    action_type VARCHAR(40) NOT NULL,
    origin VARCHAR(20) NOT NULL,
    status VARCHAR(30) NOT NULL,
    -- V010 adds a deferrable foreign key to the version of this same action.
    current_version_id UUID NOT NULL,
    idempotency_key UUID NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    CONSTRAINT pk_actions PRIMARY KEY (id),
    CONSTRAINT fk_actions_user FOREIGN KEY (tenant_id, user_id)
        REFERENCES identity.users (tenant_id, id),
    CONSTRAINT fk_actions_connection FOREIGN KEY (tenant_id, user_id, connection_id)
        REFERENCES integrations.connections (tenant_id, user_id, id),
    CONSTRAINT fk_actions_execution FOREIGN KEY (tenant_id, user_id, execution_id)
        REFERENCES agent.executions (tenant_id, user_id, id),
    CONSTRAINT uq_actions_tenant_user_id UNIQUE (tenant_id, user_id, id),
    CONSTRAINT uq_actions_idempotency UNIQUE (tenant_id, user_id, idempotency_key),
    CONSTRAINT uq_actions_execution UNIQUE (execution_id),
    CONSTRAINT ck_actions_connection_version CHECK (connection_version > 0),
    CONSTRAINT ck_actions_type CHECK (action_type IN ('CREATE_EMAIL_DRAFT', 'SEND_EMAIL', 'REPLY_TO_THREAD')),
    CONSTRAINT ck_actions_origin CHECK (
        (origin = 'AGENT' AND execution_id IS NOT NULL) OR (origin = 'MANUAL' AND execution_id IS NULL)
    ),
    CONSTRAINT ck_actions_status CHECK (
        status IN ('PROPOSED', 'AWAITING_APPROVAL', 'APPROVED', 'EXECUTING', 'SUCCEEDED',
                   'FAILED', 'UNCERTAIN', 'REJECTED', 'EXPIRED', 'CANCELLED')
    ),
    CONSTRAINT ck_actions_expiry CHECK (expires_at > created_at)
);

CREATE TABLE actions.action_versions (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    action_id UUID NOT NULL,
    version_number INTEGER NOT NULL,
    payload JSONB NOT NULL,
    payload_hash BYTEA NOT NULL,
    payload_schema_version INTEGER NOT NULL DEFAULT 1,
    created_by VARCHAR(20) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_action_versions PRIMARY KEY (id),
    CONSTRAINT fk_action_versions_action FOREIGN KEY (tenant_id, user_id, action_id)
        REFERENCES actions.actions (tenant_id, user_id, id),
    CONSTRAINT uq_action_versions_number UNIQUE (action_id, version_number),
    CONSTRAINT uq_action_versions_tenant_user_action_id UNIQUE (tenant_id, user_id, action_id, id),
    CONSTRAINT uq_action_versions_approval_key UNIQUE (tenant_id, user_id, action_id, id, payload_hash),
    CONSTRAINT ck_action_versions_versions CHECK (version_number > 0 AND payload_schema_version > 0),
    CONSTRAINT ck_action_versions_payload_hash CHECK (octet_length(payload_hash) = 32),
    CONSTRAINT ck_action_versions_created_by CHECK (created_by IN ('AGENT', 'USER'))
);

CREATE TABLE actions.action_approvals (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    action_id UUID NOT NULL,
    action_version_id UUID NOT NULL,
    approved_by_user_id UUID NOT NULL,
    decision VARCHAR(20) NOT NULL,
    payload_hash BYTEA NOT NULL,
    decided_at TIMESTAMPTZ NOT NULL,
    valid_until TIMESTAMPTZ NOT NULL,
    CONSTRAINT pk_action_approvals PRIMARY KEY (id),
    CONSTRAINT fk_action_approvals_version FOREIGN KEY (
        tenant_id, user_id, action_id, action_version_id, payload_hash
    ) REFERENCES actions.action_versions (tenant_id, user_id, action_id, id, payload_hash),
    CONSTRAINT uq_action_approvals_version UNIQUE (action_version_id),
    CONSTRAINT uq_action_approvals_attempt_key UNIQUE (tenant_id, user_id, action_id, action_version_id, id),
    CONSTRAINT ck_action_approvals_owner CHECK (approved_by_user_id = user_id),
    CONSTRAINT ck_action_approvals_decision CHECK (decision IN ('APPROVED', 'REJECTED')),
    CONSTRAINT ck_action_approvals_expiry CHECK (valid_until > decided_at)
);

CREATE TABLE actions.action_attempts (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    action_id UUID NOT NULL,
    action_version_id UUID NOT NULL,
    approval_id UUID NOT NULL,
    attempt_number INTEGER NOT NULL,
    status VARCHAR(30) NOT NULL,
    operation_key UUID NOT NULL,
    -- Logical ID so the short-lived replay ledger can be purged independently.
    mcp_grant_jti UUID,
    rfc_message_id TEXT NOT NULL,
    provider_message_id TEXT,
    provider_thread_id TEXT,
    provider_draft_id TEXT,
    provider_http_status INTEGER,
    error_code VARCHAR(100),
    reconciliation_count INTEGER NOT NULL DEFAULT 0,
    started_at TIMESTAMPTZ NOT NULL,
    dispatch_started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    last_reconciled_at TIMESTAMPTZ,
    CONSTRAINT pk_action_attempts PRIMARY KEY (id),
    CONSTRAINT fk_action_attempts_action FOREIGN KEY (tenant_id, user_id, action_id)
        REFERENCES actions.actions (tenant_id, user_id, id),
    CONSTRAINT fk_action_attempts_version FOREIGN KEY (tenant_id, user_id, action_id, action_version_id)
        REFERENCES actions.action_versions (tenant_id, user_id, action_id, id),
    CONSTRAINT fk_action_attempts_approval FOREIGN KEY (
        tenant_id, user_id, action_id, action_version_id, approval_id
    ) REFERENCES actions.action_approvals (tenant_id, user_id, action_id, action_version_id, id),
    CONSTRAINT uq_action_attempts_number UNIQUE (action_id, attempt_number),
    CONSTRAINT ck_action_attempts_counts CHECK (attempt_number > 0 AND reconciliation_count >= 0),
    CONSTRAINT ck_action_attempts_status CHECK (
        status IN ('PREPARED', 'DISPATCHING', 'SUCCEEDED', 'FAILED', 'UNCERTAIN', 'CANCELLED')
    ),
    CONSTRAINT ck_action_attempts_http_status CHECK (provider_http_status BETWEEN 100 AND 599)
);

CREATE UNIQUE INDEX uq_action_attempts_active
    ON actions.action_attempts (action_id) WHERE status IN ('PREPARED', 'DISPATCHING');
