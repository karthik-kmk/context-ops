from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class Visibility(StrEnum):
    COMPANY = "COMPANY"
    PRIVATE = "PRIVATE"


class DocumentStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    READY = "READY"
    FAILED = "FAILED"
    DELETED = "DELETED"


class VersionStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    READY = "READY"
    FAILED = "FAILED"
    SUPERSEDED = "SUPERSEDED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class NewDocument:
    id: UUID
    name: str
    visibility: Visibility
    description: str | None = None

    def __post_init__(self) -> None:
        if not self.name.strip() or len(self.name) > 255:
            raise ValueError("Document name must contain 1 to 255 characters")
        if self.description is not None and len(self.description) > 2000:
            raise ValueError("Document description exceeds 2000 characters")


@dataclass(frozen=True, slots=True)
class Document:
    id: UUID
    tenant_id: UUID
    owner_user_id: UUID
    name: str
    description: str | None
    visibility: Visibility
    active_version_id: UUID | None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None

    def is_active(self, version: DocumentVersion) -> bool:
        return (
            self.deleted_at is None
            and self.active_version_id == version.id
            and (self.tenant_id, self.id) == (version.tenant_id, version.document_id)
            and version.status is VersionStatus.READY
        )

    def effective_status(
        self, latest: DocumentVersionMetadata | None
    ) -> DocumentStatus | None:
        if self.deleted_at is not None:
            return DocumentStatus.DELETED
        if latest is not None and (latest.tenant_id, latest.document_id) != (
            self.tenant_id,
            self.id,
        ):
            raise ValueError("Version belongs to another document")
        if self.active_version_id is not None:
            return DocumentStatus.READY
        if latest is not None and latest.status in (
            VersionStatus.PENDING,
            VersionStatus.PROCESSING,
            VersionStatus.FAILED,
        ):
            return DocumentStatus(latest.status.value)
        return None


@dataclass(frozen=True, slots=True)
class NewDocumentVersion:
    id: UUID
    document_id: UUID
    version_number: int
    original_filename: str
    file_size_bytes: int
    checksum: bytes

    def __post_init__(self) -> None:
        if self.version_number <= 0:
            raise ValueError("Version number must be positive")
        if not self.original_filename.strip() or len(self.original_filename) > 255:
            raise ValueError("Original filename must contain 1 to 255 characters")
        if self.file_size_bytes <= 0:
            raise ValueError("File size must be positive")
        if len(self.checksum) != 32:
            raise ValueError("Checksum must be a SHA-256 digest")


@dataclass(frozen=True, slots=True)
class DocumentVersion:
    id: UUID
    tenant_id: UUID
    document_id: UUID
    version_number: int
    original_filename: str
    file_size_bytes: int
    status: VersionStatus
    page_count: int | None
    chunk_count: int
    embedding_model: str | None
    error_code: str | None
    created_at: datetime
    indexed_at: datetime | None


@dataclass(frozen=True, slots=True)
class DocumentVersionMetadata:
    id: UUID
    tenant_id: UUID
    document_id: UUID
    version_number: int
    status: VersionStatus
    is_active: bool
    page_count: int | None
    chunk_count: int
    embedding_model: str | None
    error_code: str | None
    created_at: datetime
    indexed_at: datetime | None
