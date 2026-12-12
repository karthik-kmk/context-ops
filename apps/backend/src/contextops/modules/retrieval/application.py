from math import hypot, isclose, isfinite
from typing import Protocol

from contextops.shared.database import AuthorizationContext
from contextops.shared.embedding import (
    EmbeddingError,
    EmbeddingErrorCode,
    EmbeddingModel,
    EmbeddingPort,
    EmbeddingVector,
)

from .domain import EvidenceCandidate, KeywordCandidate, KeywordQuery, VectorQuery

VECTOR_DIMENSIONS = 384


class RetrievalAccessDenied(PermissionError):
    pass


class RetrievalDatabaseError(RuntimeError):
    pass


class VectorRepository(Protocol):
    async def search(
        self,
        query: VectorQuery,
        context: AuthorizationContext,
        vector: EmbeddingVector,
        model: EmbeddingModel,
    ) -> tuple[EvidenceCandidate, ...]: ...


class KeywordRepository(Protocol):
    async def search(
        self, query: KeywordQuery, context: AuthorizationContext
    ) -> tuple[KeywordCandidate, ...]: ...


class RetrieveKeywordEvidence:
    def __init__(self, repository: KeywordRepository) -> None:
        self._repository = repository

    async def execute(
        self, query: KeywordQuery, context: AuthorizationContext
    ) -> tuple[KeywordCandidate, ...]:
        if not isinstance(context, AuthorizationContext):
            raise RetrievalAccessDenied("A verified caller context is required")
        return await self._repository.search(query, context)


class RetrieveVectorEvidence:
    def __init__(self, embedder: EmbeddingPort, repository: VectorRepository) -> None:
        self._embedder = embedder
        self._repository = repository

    async def execute(
        self, query: VectorQuery, context: AuthorizationContext
    ) -> tuple[EvidenceCandidate, ...]:
        if not isinstance(context, AuthorizationContext):
            raise RetrievalAccessDenied("A verified caller context is required")
        model = self._embedder.identity
        if model.dimensions != VECTOR_DIMENSIONS:
            raise EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT)
        vector = await self._embedder.embed_query(query.text)
        if (
            len(vector) != VECTOR_DIMENSIONS
            or not all(map(isfinite, vector))
            or not isclose(hypot(*vector), 1.0, abs_tol=1e-5)
        ):
            raise EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT)
        return await self._repository.search(query, context, vector, model)
