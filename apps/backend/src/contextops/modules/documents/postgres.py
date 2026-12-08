from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, and_, func, insert, literal, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from .domain import (
    Document,
    DocumentVersion,
    DocumentVersionMetadata,
    NewDocument,
    NewDocumentVersion,
    VersionStatus,
    Visibility,
)
from .models import DocumentRow, VersionRow
from .storage import source_key


def _visible() -> ColumnElement[bool]:
    return and_(
        DocumentRow.tenant_id == func.identity.current_tenant_id(),
        DocumentRow.deleted_at.is_(None),
        or_(DocumentRow.visibility == Visibility.COMPANY, _owned_private()),
    )


def _owned_private() -> ColumnElement[bool]:
    return and_(
        DocumentRow.visibility == Visibility.PRIVATE,
        DocumentRow.owner_user_id == func.identity.current_user_id(),
    )


def _manageable() -> ColumnElement[bool]:
    return or_(
        _owned_private(),
        and_(DocumentRow.visibility == Visibility.COMPANY, func.identity.is_admin()),
    )


def _active_version() -> ColumnElement[bool]:
    return and_(
        DocumentRow.active_version_id == VersionRow.id,
        VersionRow.status == VersionStatus.READY,
    )


def _document(row: DocumentRow) -> Document:
    return Document(
        row.id,
        row.tenant_id,
        row.owner_user_id,
        row.name,
        row.description,
        Visibility(row.visibility),
        row.active_version_id,
        row.created_at,
        row.updated_at,
        row.deleted_at,
    )


def _version(row: VersionRow) -> DocumentVersion:
    return DocumentVersion(
        row.id,
        row.tenant_id,
        row.document_id,
        row.version_number,
        row.original_filename,
        row.file_size_bytes,
        VersionStatus(row.status),
        row.page_count,
        row.chunk_count,
        row.embedding_model,
        row.error_code,
        row.created_at,
        row.indexed_at,
    )


class PostgresDocumentRepository:
    """Use the session supplied by an authenticated UnitOfWork transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, document: NewDocument) -> Document:
        identity = (
            await self._session.execute(
                select(
                    func.identity.current_tenant_id(),
                    func.identity.current_user_id(),
                    func.identity.is_admin(),
                )
            )
        ).one()
        tenant_id, owner_id, is_admin = identity
        if tenant_id is None or owner_id is None:
            raise PermissionError("Document creation requires an active identity")
        if document.visibility is Visibility.COMPANY and not is_admin:
            raise PermissionError("Company document creation requires an administrator")
        statement = insert(DocumentRow).values(
            id=document.id,
            tenant_id=tenant_id,
            owner_user_id=owner_id,
            name=document.name,
            description=document.description,
            visibility=document.visibility,
        )
        row = (await self._session.scalars(statement.returning(DocumentRow))).one()
        return _document(row)

    async def get(self, document_id: UUID) -> Document | None:
        row = await self._session.scalar(
            select(DocumentRow).where(_visible(), DocumentRow.id == document_id)
        )
        return _document(row) if row is not None else None

    async def list(
        self,
        *,
        limit: int,
        visibility: Visibility | None = None,
        before: tuple[datetime, UUID] | None = None,
    ) -> list[Document]:
        if limit < 1:
            raise ValueError("Limit must be positive")
        query = select(DocumentRow).where(_visible())
        if visibility is not None:
            query = query.where(DocumentRow.visibility == visibility)
        if before is not None:
            query = query.where(
                tuple_(DocumentRow.created_at, DocumentRow.id)
                < tuple_(literal(before[0]), literal(before[1]))
            )
        rows = await self._session.scalars(
            query.order_by(DocumentRow.created_at.desc(), DocumentRow.id.desc()).limit(
                limit
            )
        )
        return [_document(row) for row in rows]


class PostgresDocumentVersionRepository:
    """Use the session supplied by an authenticated UnitOfWork transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self, version: NewDocumentVersion, ingestion_config: dict[str, object]
    ) -> DocumentVersion:
        tenant_id = await self._session.scalar(
            select(DocumentRow.tenant_id).where(
                _visible(), _manageable(), DocumentRow.id == version.document_id
            )
        )
        if tenant_id is None:
            raise PermissionError("Document is unavailable for version creation")
        key = source_key(tenant_id, version.document_id, version.id)
        statement = insert(VersionRow).values(
            id=version.id,
            tenant_id=tenant_id,
            document_id=version.document_id,
            version_number=version.version_number,
            original_filename=version.original_filename,
            storage_key=key,
            content_type="application/pdf",
            file_size_bytes=version.file_size_bytes,
            checksum=version.checksum,
            ingestion_config=ingestion_config,
        )
        row = (await self._session.scalars(statement.returning(VersionRow))).one()
        return _version(row)

    async def list(
        self, document_id: UUID, *, limit: int, before: int | None = None
    ) -> list[DocumentVersionMetadata]:
        # The REST page limit is 100. Allow one additional row for cursor lookahead.
        if not 1 <= limit <= 101:
            raise ValueError("Version metadata limit must be between 1 and 101")
        projection = func.knowledge.list_document_version_metadata(
            document_id, limit, before
        ).table_valued(
            "id",
            "tenant_id",
            "document_id",
            "version_number",
            "status",
            "is_active",
            "page_count",
            "chunk_count",
            "embedding_model",
            "error_code",
            "created_at",
            "indexed_at",
        )
        visible_document = (
            select(DocumentRow.id)
            .where(_visible(), DocumentRow.id == document_id)
            .exists()
        )
        rows = await self._session.execute(
            select(projection)
            .where(visible_document)
            .order_by(projection.c.version_number.desc())
        )
        return [
            DocumentVersionMetadata(
                row.id,
                row.tenant_id,
                row.document_id,
                row.version_number,
                VersionStatus(row.status),
                row.is_active,
                row.page_count,
                row.chunk_count,
                row.embedding_model,
                row.error_code,
                row.created_at,
                row.indexed_at,
            )
            for row in rows
        ]

    async def get_active(self, document_id: UUID) -> DocumentVersion | None:
        row = await self._session.scalar(
            self._select(document_id).where(_active_version())
        )
        return _version(row) if row is not None else None

    @staticmethod
    def _select(document_id: UUID) -> Select[tuple[VersionRow]]:
        return (
            select(VersionRow)
            .join(
                DocumentRow,
                and_(
                    DocumentRow.tenant_id == VersionRow.tenant_id,
                    DocumentRow.id == VersionRow.document_id,
                ),
            )
            .where(_visible(), DocumentRow.id == document_id)
        )
