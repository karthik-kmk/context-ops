from datetime import datetime
from typing import Protocol
from uuid import UUID

from .domain import (
    Document,
    DocumentVersion,
    DocumentVersionMetadata,
    NewDocument,
    NewDocumentVersion,
    Visibility,
)


class DocumentRepository(Protocol):
    async def create(self, document: NewDocument) -> Document: ...

    async def get(self, document_id: UUID) -> Document | None: ...

    async def list(
        self,
        *,
        limit: int,
        visibility: Visibility | None = None,
        before: tuple[datetime, UUID] | None = None,
    ) -> list[Document]: ...


class DocumentVersionRepository(Protocol):
    async def create(
        self, version: NewDocumentVersion, ingestion_config: dict[str, object]
    ) -> DocumentVersion: ...

    async def list(
        self, document_id: UUID, *, limit: int, before: int | None = None
    ) -> list[DocumentVersionMetadata]: ...

    async def get_active(self, document_id: UUID) -> DocumentVersion | None: ...
