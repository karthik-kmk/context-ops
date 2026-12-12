from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from contextops.shared.database import AuthorizationContext, UnitOfWork
from contextops.shared.embedding import EmbeddingModel, EmbeddingVector

from .application import RetrievalAccessDenied, RetrievalDatabaseError
from .domain import EvidenceCandidate, VectorQuery

_SEARCH = text("""
    SELECT c.id AS chunk_id, d.id AS document_id, v.id AS version_id,
           d.name AS document_name, c.content, c.section_heading, c.section_path,
           c.page_references, c.position,
           public.cosine_distance(c.embedding, CAST(CAST(:vector AS text) AS public.vector(384))) AS distance
    FROM knowledge.documents AS d
    JOIN knowledge.document_versions AS v
      ON (v.tenant_id, v.document_id, v.id) = (d.tenant_id, d.id, d.active_version_id)
    JOIN knowledge.document_chunks AS c
      ON (c.tenant_id, c.document_id, c.document_version_id) = (v.tenant_id, v.document_id, v.id)
    WHERE d.tenant_id = :tenant
      AND identity.is_active_employee()
      AND d.deleted_at IS NULL
      AND (d.visibility = 'COMPANY' OR (d.visibility = 'PRIVATE' AND d.owner_user_id = :caller))
      AND v.status = 'READY'
      AND v.embedding_model = :model AND v.embedding_model_revision = :revision
      AND v.embedding_dimensions = :dimensions
      AND (CAST(:visibility AS text) IS NULL OR d.visibility = CAST(:visibility AS text))
      AND (cardinality(CAST(:documents AS uuid[])) = 0 OR d.id = ANY(CAST(:documents AS uuid[])))
    ORDER BY distance ASC, c.id ASC
    LIMIT :limit
""")


class PostgresVectorRepository:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def search(
        self,
        query: VectorQuery,
        context: AuthorizationContext,
        vector: EmbeddingVector,
        model: EmbeddingModel,
    ) -> tuple[EvidenceCandidate, ...]:
        if not isinstance(context, AuthorizationContext):
            raise RetrievalAccessDenied("A verified caller context is required")
        # Use the app role's vector text input and cosine grants. The vector
        # representation is a bound value, never SQL syntax.
        params = {
            "vector": "[" + ",".join(map(str, vector)) + "]",
            "tenant": context.tenant_id,
            "caller": context.user_id,
            "model": model.name,
            "revision": model.revision,
            "dimensions": model.dimensions,
            "visibility": query.visibility.value
            if query.visibility is not None
            else None,
            "documents": list(query.document_ids),
            "limit": query.limit,
        }
        try:
            async with self._uow.authenticated(context) as session:
                rows = (await session.execute(_SEARCH, params)).all()
        except PermissionError:
            raise RetrievalAccessDenied("Caller is inactive or invalid") from None
        except (SQLAlchemyError, TimeoutError):
            raise RetrievalDatabaseError("Vector search is unavailable") from None
        return tuple(
            EvidenceCandidate(
                chunk_id=row.chunk_id,
                document_id=row.document_id,
                version_id=row.version_id,
                document_name=row.document_name,
                content=row.content,
                section_heading=row.section_heading,
                section_path=tuple(row.section_path),
                page_references=tuple(row.page_references),
                position=row.position,
                rank=rank,
                cosine_similarity=1.0 - row.distance,
            )
            for rank, row in enumerate(rows, 1)
        )
