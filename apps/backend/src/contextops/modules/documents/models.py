from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import BYTEA, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from contextops.modules.identity.models import UserRow


class DocumentBase(DeclarativeBase):
    pass


class DocumentRow(DocumentBase):
    __tablename__ = "documents"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_documents"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            [UserRow.__table__.c.tenant_id, UserRow.__table__.c.id],
            name="fk_documents_owner",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "id", "active_version_id"],
            [
                "knowledge.document_versions.tenant_id",
                "knowledge.document_versions.document_id",
                "knowledge.document_versions.id",
            ],
            name="fk_documents_active_version",
            use_alter=True,
        ),
        UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id"),
        CheckConstraint(
            "visibility IN ('COMPANY', 'PRIVATE')", name="ck_documents_visibility"
        ),
        {"schema": "knowledge"},
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    visibility: Mapped[str] = mapped_column(String(20))
    active_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class VersionRow(DocumentBase):
    __tablename__ = "document_versions"
    __table_args__ = (
        CheckConstraint(
            "ingestion_generation > 0",
            name="document_versions_ingestion_generation_check",
        ),
        PrimaryKeyConstraint("id", name="pk_document_versions"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["knowledge.documents.tenant_id", "knowledge.documents.id"],
            name="fk_document_versions_document",
        ),
        UniqueConstraint("storage_key", name="uq_document_versions_storage_key"),
        UniqueConstraint(
            "document_id", "version_number", name="uq_document_versions_number"
        ),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "id",
            name="uq_document_versions_tenant_document_id",
        ),
        CheckConstraint(
            "version_number > 0", name="ck_document_versions_version_number"
        ),
        CheckConstraint(
            "content_type = 'application/pdf'", name="ck_document_versions_content_type"
        ),
        CheckConstraint("file_size_bytes > 0", name="ck_document_versions_file_size"),
        CheckConstraint(
            "octet_length(checksum) = 32", name="ck_document_versions_checksum"
        ),
        CheckConstraint("page_count > 0", name="ck_document_versions_page_count"),
        CheckConstraint("chunk_count >= 0", name="ck_document_versions_chunk_count"),
        CheckConstraint(
            "embedding_dimensions > 0", name="ck_document_versions_embedding_dimensions"
        ),
        CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'READY', 'FAILED', 'SUPERSEDED', 'CANCELLED')",
            name="ck_document_versions_status",
        ),
        Index(
            "uq_document_versions_active_ingestion",
            "document_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING', 'PROCESSING')"),
        ),
        {"schema": "knowledge"},
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid)
    document_id: Mapped[UUID] = mapped_column(Uuid)
    version_number: Mapped[int]
    ingestion_generation: Mapped[int] = mapped_column(server_default=text("1"))
    original_filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(String(100))
    file_size_bytes: Mapped[int] = mapped_column(BigInteger)
    checksum: Mapped[bytes] = mapped_column(BYTEA)
    page_count: Mapped[int | None]
    chunk_count: Mapped[int] = mapped_column(server_default=text("0"))
    status: Mapped[str] = mapped_column(String(20), server_default=text("'PENDING'"))
    parser_version: Mapped[str | None] = mapped_column(String(100))
    chunking_version: Mapped[str | None] = mapped_column(String(50))
    embedding_model: Mapped[str | None] = mapped_column(String(150))
    embedding_model_revision: Mapped[str | None] = mapped_column(String(150))
    embedding_dimensions: Mapped[int | None]
    ingestion_config: Mapped[dict[str, object]] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
