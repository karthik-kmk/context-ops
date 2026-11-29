CREATE TABLE integrations.connections (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    provider VARCHAR(30) NOT NULL,
    provider_account_id VARCHAR(255) NOT NULL,
    provider_email VARCHAR(254) NOT NULL,
    status VARCHAR(30) NOT NULL,
    granted_scopes TEXT[] NOT NULL,
    connection_version INTEGER NOT NULL DEFAULT 1,
    connected_at TIMESTAMPTZ NOT NULL,
    disconnected_at TIMESTAMPTZ,
    last_success_at TIMESTAMPTZ,
    last_error_code VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_connections PRIMARY KEY (id),
    CONSTRAINT fk_connections_user FOREIGN KEY (tenant_id, user_id)
        REFERENCES identity.users (tenant_id, id),
    CONSTRAINT uq_connections_tenant_user_provider UNIQUE (tenant_id, user_id, provider),
    CONSTRAINT uq_connections_tenant_user_id UNIQUE (tenant_id, user_id, id),
    CONSTRAINT ck_connections_provider CHECK (provider = 'GMAIL'),
    CONSTRAINT ck_connections_status CHECK (status IN ('CONNECTED', 'REAUTH_REQUIRED', 'DISCONNECTED')),
    CONSTRAINT ck_connections_version CHECK (connection_version > 0)
);

CREATE TABLE integrations.credentials (
    connection_id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    encrypted_access_token BYTEA NOT NULL,
    access_token_nonce BYTEA NOT NULL,
    encrypted_refresh_token BYTEA NOT NULL,
    refresh_token_nonce BYTEA NOT NULL,
    access_token_expires_at TIMESTAMPTZ NOT NULL,
    encryption_key_version INTEGER NOT NULL,
    credential_version INTEGER NOT NULL DEFAULT 1,
    last_refreshed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_credentials PRIMARY KEY (connection_id),
    CONSTRAINT fk_credentials_connection FOREIGN KEY (tenant_id, user_id, connection_id)
        REFERENCES integrations.connections (tenant_id, user_id, id),
    CONSTRAINT ck_credentials_access_token_encoding CHECK (
        octet_length(access_token_nonce) = 12 AND octet_length(encrypted_access_token) >= 16
    ),
    CONSTRAINT ck_credentials_refresh_token_encoding CHECK (
        octet_length(refresh_token_nonce) = 12 AND octet_length(encrypted_refresh_token) >= 16
    ),
    CONSTRAINT ck_credentials_versions CHECK (encryption_key_version > 0 AND credential_version > 0)
);

CREATE TABLE integrations.oauth_states (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    session_id UUID NOT NULL,
    provider VARCHAR(30) NOT NULL,
    state_hash BYTEA NOT NULL,
    encrypted_code_verifier BYTEA NOT NULL,
    code_verifier_nonce BYTEA NOT NULL,
    encryption_key_version INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    CONSTRAINT pk_oauth_states PRIMARY KEY (id),
    CONSTRAINT fk_oauth_states_session FOREIGN KEY (tenant_id, user_id, session_id)
        REFERENCES identity.sessions (tenant_id, user_id, id),
    CONSTRAINT uq_oauth_states_state_hash UNIQUE (state_hash),
    CONSTRAINT ck_oauth_states_provider CHECK (provider = 'GMAIL'),
    CONSTRAINT ck_oauth_states_state_hash CHECK (octet_length(state_hash) = 32),
    CONSTRAINT ck_oauth_states_code_verifier_encoding CHECK (
        octet_length(code_verifier_nonce) = 12 AND octet_length(encrypted_code_verifier) >= 16
    ),
    CONSTRAINT ck_oauth_states_encryption_key_version CHECK (encryption_key_version > 0),
    CONSTRAINT ck_oauth_states_expiry CHECK (expires_at > created_at),
    CONSTRAINT ck_oauth_states_consumption CHECK (consumed_at >= created_at AND consumed_at < expires_at)
);

CREATE TABLE integrations.mcp_execution_grants (
    jti UUID,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    connection_id UUID NOT NULL,
    connection_version INTEGER NOT NULL,
    execution_id UUID,
    -- V010 adds the ownership-safe action reference after both modules exist.
    action_id UUID,
    operation VARCHAR(50) NOT NULL,
    payload_hash BYTEA NOT NULL,
    issued_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT pk_mcp_execution_grants PRIMARY KEY (jti),
    CONSTRAINT fk_mcp_execution_grants_connection FOREIGN KEY (tenant_id, user_id, connection_id)
        REFERENCES integrations.connections (tenant_id, user_id, id),
    CONSTRAINT fk_mcp_execution_grants_execution FOREIGN KEY (tenant_id, user_id, execution_id)
        REFERENCES agent.executions (tenant_id, user_id, id),
    CONSTRAINT ck_mcp_execution_grants_connection_version CHECK (connection_version > 0),
    CONSTRAINT ck_mcp_execution_grants_payload_hash CHECK (octet_length(payload_hash) = 32),
    CONSTRAINT ck_mcp_execution_grants_expiry CHECK (expires_at > issued_at),
    CONSTRAINT ck_mcp_execution_grants_consumption CHECK (consumed_at >= issued_at AND consumed_at < expires_at)
);
