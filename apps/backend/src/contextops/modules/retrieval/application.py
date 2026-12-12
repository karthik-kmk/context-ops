from math import hypot, isclose, isfinite
from time import perf_counter
from typing import Protocol

import structlog

from contextops.shared.database import AuthorizationContext
from contextops.shared.embedding import (
    EmbeddingError,
    EmbeddingErrorCode,
    EmbeddingModel,
    EmbeddingPort,
    EmbeddingVector,
)

from .domain import EvidenceCandidate, KeywordCandidate, RetrievalQuery

VECTOR_DIMENSIONS = 384
log = structlog.get_logger(__name__)


class RetrievalAccessDenied(PermissionError):
    pass


class RetrievalDatabaseError(RuntimeError):
    pass


class RetrievalDatabaseUnavailable(RetrievalDatabaseError):
    pass


class VectorRepository(Protocol):
    async def search(
        self,
        query: RetrievalQuery,
        context: AuthorizationContext,
        vector: EmbeddingVector,
        model: EmbeddingModel,
    ) -> tuple[EvidenceCandidate, ...]: ...


class KeywordRepository(Protocol):
    async def search(
        self, query: RetrievalQuery, context: AuthorizationContext
    ) -> tuple[KeywordCandidate, ...]: ...


class RetrieveKeywordEvidence:
    def __init__(self, repository: KeywordRepository) -> None:
        self._repository = repository

    async def execute(
        self, query: RetrievalQuery, context: AuthorizationContext
    ) -> tuple[KeywordCandidate, ...]:
        if not isinstance(context, AuthorizationContext):
            raise RetrievalAccessDenied("A verified caller context is required")
        start = perf_counter()
        try:
            return await self._repository.search(query, context)
        finally:
            log.debug(
                "retrieval_keyword_search", elapsed_ms=(perf_counter() - start) * 1000
            )


class RetrieveVectorEvidence:
    def __init__(self, embedder: EmbeddingPort, repository: VectorRepository) -> None:
        self._embedder = embedder
        self._repository = repository

    async def execute(
        self, query: RetrievalQuery, context: AuthorizationContext
    ) -> tuple[EvidenceCandidate, ...]:
        if not isinstance(context, AuthorizationContext):
            raise RetrievalAccessDenied("A verified caller context is required")
        model = self._embedder.identity
        if model.dimensions != VECTOR_DIMENSIONS:
            raise EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT)
        start = perf_counter()
        try:
            vector = await self._embedder.embed_query(query.text)
        finally:
            log.debug("retrieval_embedding", elapsed_ms=(perf_counter() - start) * 1000)
        if (
            len(vector) != VECTOR_DIMENSIONS
            or not all(map(isfinite, vector))
            or not isclose(hypot(*vector), 1.0, abs_tol=1e-5)
        ):
            raise EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT)
        start = perf_counter()
        try:
            return await self._repository.search(query, context, vector, model)
        finally:
            log.debug(
                "retrieval_vector_search", elapsed_ms=(perf_counter() - start) * 1000
            )
