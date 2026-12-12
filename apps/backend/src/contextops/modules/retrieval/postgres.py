from typing import Any
from uuid import UUID

from sqlalchemy import Row, text
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.sql.elements import TextClause

from contextops.shared.database import AuthorizationContext, UnitOfWork
from contextops.shared.embedding import EmbeddingModel, EmbeddingVector

from .application import (
    RetrievalAccessDenied,
    RetrievalDatabaseError,
    RetrievalDatabaseUnavailable,
)
from .domain import (
    MAX_CANDIDATE_LIMIT,
    ChunkEvidence,
    EvidenceCandidate,
    KeywordCandidate,
    RetrievalQuery,
)
from .evidence import AdjacentChunk, EvidenceIntegrityError

_METADATA = """
    c.id AS chunk_id, d.id AS document_id, v.id AS version_id,
    d.name AS document_name, c.content, c.section_heading, c.section_path,
    c.page_references, c.position
"""
_JOIN = """
    FROM knowledge.documents AS d
    JOIN knowledge.document_versions AS v
      ON (v.tenant_id, v.document_id, v.id) = (d.tenant_id, d.id, d.active_version_id)
    JOIN knowledge.document_chunks AS c
      ON (c.tenant_id, c.document_id, c.document_version_id) = (v.tenant_id, v.document_id, v.id)
"""
_SCOPE = """
    WHERE d.tenant_id = :tenant
      AND identity.is_active_employee()
      AND d.deleted_at IS NULL
      AND (d.visibility = 'COMPANY' OR (d.visibility = 'PRIVATE' AND d.owner_user_id = :caller))
      AND v.status = 'READY'
      AND (CAST(:visibility AS text) IS NULL OR d.visibility = CAST(:visibility AS text))
      AND (cardinality(CAST(:documents AS uuid[])) = 0 OR d.id = ANY(CAST(:documents AS uuid[])))
"""
_SEARCH = text(f"""
    SELECT {_METADATA},
           public.cosine_distance(c.embedding, CAST(CAST(:vector AS text) AS public.vector(384))) AS distance
    {_JOIN}
    {_SCOPE}
      AND v.embedding_model = :model AND v.embedding_model_revision = :revision
      AND v.embedding_dimensions = :dimensions
    ORDER BY distance ASC, c.id ASC
    LIMIT :limit
""")
_KEYWORD_SEARCH = text(f"""
    SELECT {_METADATA}, ts_rank_cd(c.search_vector, q.terms) AS keyword_score
    {_JOIN}
    CROSS JOIN (SELECT websearch_to_tsquery('pg_catalog.english', :keyword) AS terms) AS q
    {_SCOPE}
      AND numnode(q.terms) > 0
      AND c.search_vector @@ q.terms
    ORDER BY keyword_score DESC, c.id ASC
    LIMIT :limit
""")
_CURRENT_EVIDENCE = text(f"""
    SELECT {_METADATA}
    {_JOIN}
    {_SCOPE}
      AND c.id = ANY(CAST(:chunks AS uuid[]))
""")
_NEIGHBORS = text(f"""
    SELECT a.id AS anchor_id, {_METADATA}
    {_JOIN}
    JOIN knowledge.document_chunks AS a
      ON (a.tenant_id, a.document_id, a.document_version_id) =
         (c.tenant_id, c.document_id, c.document_version_id)
     AND c.position IN (a.position - 1, a.position + 1)
    {_SCOPE}
      AND a.id = ANY(CAST(:anchors AS uuid[]))
""")
_TRANSIENT_SQLSTATES = {
    "40001",
    "40P01",
    "55P03",
    "57014",
    "53300",
    "57P01",
    "57P02",
    "57P03",
}


def _scope_params(
    query: RetrievalQuery, context: AuthorizationContext
) -> dict[str, object]:
    if not isinstance(context, AuthorizationContext):
        raise RetrievalAccessDenied("A verified caller context is required")
    return {
        "tenant": context.tenant_id,
        "caller": context.user_id,
        "visibility": query.visibility.value if query.visibility is not None else None,
        "documents": list(query.document_ids),
        "limit": query.limit,
    }


async def _search_rows(
    uow: UnitOfWork,
    context: AuthorizationContext,
    statement: TextClause,
    params: dict[str, object],
    failure_message: str,
) -> list[Row[Any]]:
    try:
        async with uow.authenticated(context) as session:
            return list((await session.execute(statement, params)).all())
    except PermissionError:
        raise RetrievalAccessDenied("Caller is inactive or invalid") from None
    except (PoolTimeout, TimeoutError):
        raise RetrievalDatabaseUnavailable(failure_message) from None
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None) or ""
        if state == "42501" or state.startswith("28"):
            raise RetrievalAccessDenied("Retrieval authorization failed") from None
        if (
            exc.connection_invalidated
            or state.startswith("08")
            or state in _TRANSIENT_SQLSTATES
            or (not state and isinstance(exc, OperationalError))
        ):
            raise RetrievalDatabaseUnavailable(failure_message) from None
        raise RetrievalDatabaseError(failure_message) from None
    except SQLAlchemyError:
        raise RetrievalDatabaseError(failure_message) from None


class PostgresVectorRepository:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def search(
        self,
        query: RetrievalQuery,
        context: AuthorizationContext,
        vector: EmbeddingVector,
        model: EmbeddingModel,
    ) -> tuple[EvidenceCandidate, ...]:
        # Use the app role's vector text input and cosine grants. The vector
        # representation is a bound value, never SQL syntax.
        params = {
            **_scope_params(query, context),
            "vector": "[" + ",".join(map(str, vector)) + "]",
            "model": model.name,
            "revision": model.revision,
            "dimensions": model.dimensions,
        }
        rows = await _search_rows(
            self._uow, context, _SEARCH, params, "Vector search is unavailable"
        )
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


class PostgresKeywordRepository:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def search(
        self, query: RetrievalQuery, context: AuthorizationContext
    ) -> tuple[KeywordCandidate, ...]:
        params = {**_scope_params(query, context), "keyword": query.text}
        rows = await _search_rows(
            self._uow, context, _KEYWORD_SEARCH, params, "Keyword search is unavailable"
        )
        return tuple(
            KeywordCandidate(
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
                keyword_score=row.keyword_score,
            )
            for rank, row in enumerate(rows, 1)
        )


class PostgresEvidenceRevalidator:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def current(
        self,
        query: RetrievalQuery,
        context: AuthorizationContext,
        chunk_ids: tuple[UUID, ...],
    ) -> dict[UUID, ChunkEvidence]:
        params = {**_scope_params(query, context), "chunks": list(chunk_ids)}
        rows = await _search_rows(
            self._uow,
            context,
            _CURRENT_EVIDENCE,
            params,
            "Evidence revalidation failed",
        )
        return {row.chunk_id: _chunk(row) for row in rows}

    async def neighbors(
        self,
        query: RetrievalQuery,
        context: AuthorizationContext,
        anchor_ids: tuple[UUID, ...],
    ) -> tuple[AdjacentChunk, ...]:
        if len(anchor_ids) > MAX_CANDIDATE_LIMIT:
            raise EvidenceIntegrityError("Too many neighbor anchors")
        params = {**_scope_params(query, context), "anchors": list(anchor_ids)}
        rows = await _search_rows(
            self._uow, context, _NEIGHBORS, params, "Evidence neighbor read failed"
        )
        return tuple(AdjacentChunk(row.anchor_id, _chunk(row)) for row in rows)


def _chunk(row: Row[Any]) -> ChunkEvidence:
    return ChunkEvidence(
        chunk_id=row.chunk_id,
        document_id=row.document_id,
        version_id=row.version_id,
        document_name=row.document_name,
        content=row.content,
        section_heading=row.section_heading,
        section_path=tuple(row.section_path),
        page_references=tuple(row.page_references),
        position=row.position,
    )
