import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from math import isfinite
from time import perf_counter
from typing import Protocol
from uuid import UUID

import structlog

from contextops.shared.database import AuthorizationContext
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode

from .application import (
    RetrievalAccessDenied,
    RetrievalDatabaseUnavailable,
    RetrieveKeywordEvidence,
    RetrieveVectorEvidence,
)
from .domain import (
    MAX_CANDIDATE_LIMIT,
    ChunkEvidence,
    EvidenceCandidate,
    HybridCandidate,
    HybridQuery,
    HybridResult,
    KeywordCandidate,
    KeywordRank,
    RetrievalMode,
    RetrievalQuery,
    RetrievalWarning,
    VectorRank,
)
from .reranking import Reranker, RerankerOutputError, RerankerUnavailable, RerankPassage

_RRF_K = 60
_EMBEDDING_UNAVAILABLE = {
    EmbeddingErrorCode.MODEL_UNAVAILABLE,
    EmbeddingErrorCode.INFERENCE_FAILED,
}
log = structlog.get_logger(__name__)


class RetrievalUnavailable(RuntimeError):
    pass


class EvidenceRevalidator(Protocol):
    async def current(
        self,
        query: RetrievalQuery,
        context: AuthorizationContext,
        chunk_ids: tuple[UUID, ...],
    ) -> Mapping[UUID, ChunkEvidence]: ...


@dataclass(frozen=True, slots=True)
class RetrievalDeadlines:
    vector: float = 30.0
    keyword: float = 5.0
    overall: float = 35.0
    rerank: float = 5.0

    def __post_init__(self) -> None:
        if not (
            all(
                isfinite(value) and value > 0
                for value in (self.vector, self.keyword, self.overall)
            )
            and max(self.vector, self.keyword) <= self.overall <= 120
            and 0 < self.rerank <= 5
        ):
            raise ValueError("Invalid retrieval deadlines")


def _by_chunk[T: (EvidenceCandidate, KeywordCandidate)](
    rows: Sequence[T],
) -> dict[UUID, T]:
    distinct: dict[UUID, T] = {}
    for row in rows:
        if row.rank < 1:
            raise ValueError("Retrieval rank must be one-based")
        first = distinct.get(row.chunk_id)
        if first is None or row.rank < first.rank:
            distinct[row.chunk_id] = row
    return distinct


def fuse(
    vector: Sequence[EvidenceCandidate],
    keyword: Sequence[KeywordCandidate],
    limit: int = MAX_CANDIDATE_LIMIT,
) -> tuple[HybridCandidate, ...]:
    if type(limit) is not int or not 1 <= limit <= MAX_CANDIDATE_LIMIT:
        raise ValueError("Invalid fusion limit")
    vectors, keywords = _by_chunk(vector), _by_chunk(keyword)
    combined = []
    for chunk_id in vectors.keys() | keywords.keys():
        v, k = vectors.get(chunk_id), keywords.get(chunk_id)
        evidence = vectors[chunk_id] if v is not None else keywords[chunk_id]
        if (
            v is not None
            and k is not None
            and (v.document_id, v.version_id) != (k.document_id, k.version_id)
        ):
            raise ValueError("Retrieval branches disagreed on chunk identity")
        combined.append(
            HybridCandidate(
                evidence=evidence,
                rank=0,
                rrf_score=(1 / (_RRF_K + v.rank) if v is not None else 0)
                + (1 / (_RRF_K + k.rank) if k is not None else 0),
                vector=VectorRank(v.rank, v.cosine_similarity)
                if v is not None
                else None,
                keyword=KeywordRank(k.rank, k.keyword_score) if k is not None else None,
            )
        )
    combined.sort(key=lambda item: (-item.rrf_score, item.evidence.chunk_id))
    return tuple(
        replace(item, rank=rank, rrf_rank=rank)
        for rank, item in enumerate(combined[:limit], 1)
    )


async def _attempt[T](
    operation: Callable[[], Awaitable[T]], seconds: float, *, embedding: bool = False
) -> T | None:
    try:
        async with asyncio.timeout(seconds):
            return await operation()
    except (RetrievalDatabaseUnavailable, TimeoutError):
        return None
    except EmbeddingError as exc:
        if embedding and exc.code in _EMBEDDING_UNAVAILABLE:
            return None
        raise


def _current_rows[T: (EvidenceCandidate, KeywordCandidate)](
    rows: Sequence[T], current: Mapping[UUID, ChunkEvidence]
) -> tuple[T, ...]:
    return tuple(
        row
        for row in rows
        if (now := current.get(row.chunk_id)) is not None
        and (now.document_id, now.version_id) == (row.document_id, row.version_id)
    )


class RetrieveKnowledge:
    def __init__(
        self,
        vector: RetrieveVectorEvidence,
        keyword: RetrieveKeywordEvidence,
        revalidator: EvidenceRevalidator,
        deadlines: RetrievalDeadlines = RetrievalDeadlines(),
        *,
        reranker: Reranker | None = None,
    ) -> None:
        self._vector = vector
        self._keyword = keyword
        self._revalidator = revalidator
        self._deadlines = deadlines
        self._reranker = reranker

    async def execute(
        self, query: HybridQuery, context: AuthorizationContext
    ) -> HybridResult:
        if not isinstance(context, AuthorizationContext):
            raise RetrievalAccessDenied("A verified caller context is required")
        start = perf_counter()
        try:
            async with asyncio.timeout(self._deadlines.overall):
                return await self._execute(query, context)
        except (TimeoutError, RetrievalDatabaseUnavailable):
            raise RetrievalUnavailable("Retrieval is unavailable") from None
        finally:
            log.debug("retrieval_overall", elapsed_ms=(perf_counter() - start) * 1000)

    async def _execute(
        self, query: HybridQuery, context: AuthorizationContext
    ) -> HybridResult:
        branch_query = query.branch_query
        vector_task = asyncio.create_task(
            _attempt(
                lambda: self._vector.execute(branch_query, context),
                self._deadlines.vector,
                embedding=True,
            )
        )
        keyword_task = asyncio.create_task(
            _attempt(
                lambda: self._keyword.execute(branch_query, context),
                self._deadlines.keyword,
            )
        )
        try:
            vector, keyword = await asyncio.gather(vector_task, keyword_task)
        finally:
            for task in (vector_task, keyword_task):
                if not task.done() and not task.cancelling():
                    task.cancel()
            cleanup = asyncio.gather(vector_task, keyword_task, return_exceptions=True)
            cancelled = False
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    # A second cancellation must not interrupt session cleanup.
                    cancelled = True
            if cancelled:
                raise asyncio.CancelledError

        if vector is None and keyword is None:
            raise RetrievalUnavailable("Both retrieval branches are unavailable")
        warnings: tuple[RetrievalWarning, ...]
        if vector is None:
            mode, warnings = (
                RetrievalMode.KEYWORD_ONLY,
                (RetrievalWarning.VECTOR_UNAVAILABLE,),
            )
        elif keyword is None:
            mode, warnings = (
                RetrievalMode.VECTOR_ONLY,
                (RetrievalWarning.KEYWORD_UNAVAILABLE,),
            )
        else:
            mode, warnings = RetrievalMode.HYBRID, ()

        v, k = vector or (), keyword or ()
        current = await self._revalidator.current(
            branch_query,
            context,
            tuple(dict.fromkeys(row.chunk_id for row in (*v, *k))),
        )
        start = perf_counter()
        limit = MAX_CANDIDATE_LIMIT if self._reranker is not None else query.limit
        fused = fuse(_current_rows(v, current), _current_rows(k, current), limit)
        result = tuple(
            replace(item, evidence=current[item.evidence.chunk_id]) for item in fused
        )
        log.debug("retrieval_fusion", elapsed_ms=(perf_counter() - start) * 1000)
        if self._reranker is None or not result:
            return HybridResult(result, mode, warnings)
        ranked, warning = await self._rerank(self._reranker, query.text, result)
        after = await self._revalidator.current(
            branch_query, context, tuple(item.evidence.chunk_id for item in ranked)
        )
        authorized: list[HybridCandidate] = []
        for item in ranked:
            old = item.evidence
            fresh = after.get(old.chunk_id)
            if fresh is not None and (fresh.document_id, fresh.version_id) == (
                old.document_id,
                old.version_id,
            ):
                authorized.append(
                    replace(item, evidence=fresh, rank=len(authorized) + 1)
                )
        if warning is not None:
            warnings = (*warnings, warning)
        return HybridResult(
            tuple(authorized[: query.limit]), mode, warnings, reranked=warning is None
        )

    async def _rerank(
        self, reranker: Reranker, query: str, fused: tuple[HybridCandidate, ...]
    ) -> tuple[tuple[HybridCandidate, ...], RetrievalWarning | None]:
        passages = tuple(
            RerankPassage(item.evidence.section_heading, item.evidence.content)
            for item in fused
        )
        start = perf_counter()
        try:
            async with asyncio.timeout(self._deadlines.rerank):
                scores = await reranker.score(query, passages)
        except RerankerUnavailable:
            return fused, RetrievalWarning.RERANKER_UNAVAILABLE
        except TimeoutError:
            return fused, RetrievalWarning.RERANKER_TIMEOUT
        finally:
            log.debug("retrieval_reranking", elapsed_ms=(perf_counter() - start) * 1000)
        if len(scores) != len(fused) or not all(map(isfinite, scores)):
            raise RerankerOutputError("Reranker returned invalid scores")
        ranked = sorted(
            zip(scores, fused, strict=True),
            key=lambda pair: (-pair[0], pair[1].rrf_rank, pair[1].evidence.chunk_id),
        )
        return tuple(
            replace(item, reranker_score=score) for score, item in ranked
        ), None
