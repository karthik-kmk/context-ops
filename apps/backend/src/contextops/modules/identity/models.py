from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import BYTEA
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class IdentityBase(DeclarativeBase):
    pass


class TenantRow(IdentityBase):
    __tablename__ = "tenants"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_tenants"),
        UniqueConstraint("slug", name="uq_tenants_slug"),
        CheckConstraint("status IN ('ACTIVE', 'INACTIVE')", name="ck_tenants_status"),
        {"schema": "identity"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(String(150))
    slug: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), server_default=text("'ACTIVE'"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class UserRow(IdentityBase):
    __tablename__ = "users"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_users"),
        ForeignKeyConstraint(
            ["tenant_id"], ["identity.tenants.id"], name="fk_users_tenant"
        ),
        UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id"),
        UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),
        CheckConstraint(
            "email <> '' AND email = lower(email) AND email !~ '^[[:space:]]|[[:space:]]$'",
            name="ck_users_email_normalized",
        ),
        CheckConstraint("role IN ('ADMIN', 'EMPLOYEE')", name="ck_users_role"),
        CheckConstraint("status IN ('ACTIVE', 'INACTIVE')", name="ck_users_status"),
        Index("idx_users_tenant_status_role", "tenant_id", "status", "role"),
        Index("idx_users_tenant_created", "tenant_id", desc("created_at"), desc("id")),
        {"schema": "identity"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, server_default=text("gen_random_uuid()"))
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    email: Mapped[str] = mapped_column(String(254))
    full_name: Mapped[str] = mapped_column(String(150))
    password_hash: Mapped[str] = mapped_column(
        Text, deferred=True, deferred_raiseload=True
    )
    role: Mapped[str] = mapped_column(String(20), server_default=text("'EMPLOYEE'"))
    status: Mapped[str] = mapped_column(String(20), server_default=text("'ACTIVE'"))
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, server_default=text("true")
    )
    temporary_password_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SessionRow(IdentityBase):
    __tablename__ = "sessions"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_sessions"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["identity.users.tenant_id", "identity.users.id"],
            name="fk_sessions_user",
        ),
        UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
        UniqueConstraint(
            "tenant_id", "user_id", "id", name="uq_sessions_tenant_user_id"
        ),
        CheckConstraint(
            "octet_length(token_hash) = 32", name="ck_sessions_token_hash_length"
        ),
        CheckConstraint("expires_at > created_at", name="ck_sessions_expires_at"),
        CheckConstraint(
            "last_seen_at >= created_at AND last_seen_at < expires_at",
            name="ck_sessions_last_seen_at",
        ),
        CheckConstraint("revoked_at >= created_at", name="ck_sessions_revoked_at"),
        Index("idx_sessions_expires", "expires_at"),
        {"schema": "identity"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, server_default=text("gen_random_uuid()"))
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    token_hash: Mapped[bytes] = mapped_column(
        BYTEA, deferred=True, deferred_raiseload=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revocation_reason: Mapped[str | None] = mapped_column(String(40))
