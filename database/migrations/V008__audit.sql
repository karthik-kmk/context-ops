CREATE TABLE audit.events (
    id UUID DEFAULT gen_random_uuid(),
    tenant_id UUID,
    actor_user_id UUID,
    actor_type VARCHAR(20) NOT NULL,
    event_type VARCHAR(100) NOT NULL,
    resource_type VARCHAR(50) NOT NULL,
    resource_id UUID,
    outcome VARCHAR(20) NOT NULL,
    metadata JSONB NOT NULL,
    correlation_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_audit_events PRIMARY KEY (id),
    CONSTRAINT fk_audit_events_tenant FOREIGN KEY (tenant_id) REFERENCES identity.tenants (id),
    CONSTRAINT fk_audit_events_actor FOREIGN KEY (tenant_id, actor_user_id)
        REFERENCES identity.users (tenant_id, id),
    CONSTRAINT ck_audit_events_actor_type CHECK (actor_type IN ('USER', 'SYSTEM', 'SERVICE', 'ANONYMOUS')),
    CONSTRAINT ck_audit_events_actor_ownership CHECK (
        (actor_user_id IS NULL OR tenant_id IS NOT NULL)
        AND (actor_type <> 'USER' OR actor_user_id IS NOT NULL)
    ),
    CONSTRAINT ck_audit_events_outcome CHECK (outcome IN ('SUCCESS', 'FAILURE', 'DENIED', 'UNCERTAIN')),
    CONSTRAINT ck_audit_events_metadata CHECK (jsonb_typeof(metadata) = 'object')
);
