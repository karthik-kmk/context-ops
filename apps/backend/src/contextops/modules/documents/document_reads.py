from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from .domain import DocumentStatus, Visibility

_DOCUMENTS = """
    SELECT d.id, d.name, d.description, d.visibility, d.owner_user_id, d.created_at,
           d.updated_at, lifecycle.status,
           CASE WHEN active.id IS NOT NULL THEN jsonb_build_object(
               'id', active.id, 'version_number', active.version_number,
               'page_count', active.page_count, 'chunk_count', active.chunk_count,
               'file_size_bytes', active.file_size_bytes, 'indexed_at', active.indexed_at
           ) END AS active_version,
           CASE WHEN latest.id IS NOT NULL THEN jsonb_build_object(
               'id', latest.id, 'version_number', latest.version_number,
               'status', latest.status, 'error_code', latest.error_code
           ) END AS latest_version
    FROM knowledge.documents AS d
    LEFT JOIN knowledge.document_versions AS active
        ON (active.tenant_id, active.document_id, active.id) =
           (d.tenant_id, d.id, d.active_version_id) AND active.status = 'READY'
    LEFT JOIN LATERAL knowledge.list_document_version_metadata(d.id, 1, NULL) AS latest ON true
    CROSS JOIN LATERAL (
        SELECT CASE WHEN active.id IS NOT NULL THEN 'READY'
                    WHEN latest.status IN ('PENDING', 'PROCESSING', 'FAILED') THEN latest.status
                    WHEN latest.id IS NULL THEN 'PENDING'
                    ELSE 'FAILED' END AS status
    ) AS lifecycle
    WHERE d.tenant_id = :tenant AND d.deleted_at IS NULL
      AND (d.visibility = 'COMPANY' OR (d.visibility = 'PRIVATE' AND d.owner_user_id = :owner))
"""


class PostgresDocumentReads:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(
        self,
        tenant: UUID,
        owner: UUID,
        q: str,
        visibility: Visibility | None,
        status: DocumentStatus | None,
        limit: int,
        before: tuple[datetime, UUID] | None,
    ) -> Sequence[RowMapping]:
        filters = []
        parameters: dict[str, object] = {
            "tenant": tenant,
            "owner": owner,
            "limit": limit,
        }
        if q:
            filters.append("AND strpos(lower(d.name), :q) > 0")
            parameters["q"] = q
        if visibility is not None:
            filters.append("AND d.visibility = :visibility")
            parameters["visibility"] = visibility
        if status is not None:
            filters.append("AND lifecycle.status = :status")
            parameters["status"] = status
        if before is not None:
            filters.append("AND (d.created_at, d.id) < (:created, :identifier)")
            parameters.update(created=before[0], identifier=before[1])
        query = text(
            " ".join(
                [
                    _DOCUMENTS,
                    *filters,
                    "ORDER BY d.created_at DESC, d.id DESC LIMIT :limit",
                ]
            )
        )
        return (await self._session.execute(query, parameters)).mappings().all()

    async def get(self, tenant: UUID, owner: UUID, document: UUID) -> RowMapping | None:
        return (
            (
                await self._session.execute(
                    text(_DOCUMENTS + " AND d.id = :document"),
                    {"tenant": tenant, "owner": owner, "document": document},
                )
            )
            .mappings()
            .one_or_none()
        )
