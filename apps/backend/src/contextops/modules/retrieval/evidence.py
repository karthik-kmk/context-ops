import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from math import isfinite
from typing import Protocol
from uuid import UUID

from contextops.shared.database import AuthorizationContext

from .application import RetrievalAccessDenied, RetrievalDatabaseUnavailable
from .domain import (
    MAX_CANDIDATE_LIMIT,
    ChunkEvidence,
    HybridCandidate,
    HybridQuery,
    HybridResult,
    KeywordRank,
    RetrievalMode,
    RetrievalQuery,
    RetrievalWarning,
    VectorRank,
)
from .hybrid import EvidenceRevalidator, RetrievalUnavailable


class EvidenceIntegrityError(RuntimeError):
    pass


class EvidenceTokenizer(Protocol):
    def count(self, text: str, *, special_tokens: bool = False) -> int: ...


@dataclass(frozen=True, slots=True)
class AdjacentChunk:
    anchor_id: UUID
    chunk: ChunkEvidence


class NeighborRepository(Protocol):
    async def neighbors(
        self,
        query: RetrievalQuery,
        context: AuthorizationContext,
        anchor_ids: tuple[UUID, ...],
    ) -> tuple[AdjacentChunk, ...]: ...


@dataclass(frozen=True, slots=True)
class EvidenceLimits:
    anchors: int = 5
    chunks: int = 8
    tokens: int = 4000
    timeout: float = 5.0

    def __post_init__(self) -> None:
        if (
            any(
                type(value) is not int
                for value in (self.anchors, self.chunks, self.tokens)
            )
            or not 1 <= self.anchors <= self.chunks <= MAX_CANDIDATE_LIMIT
            or not 1 <= self.tokens <= 8192
            or not isfinite(self.timeout)
            or not 0 < self.timeout <= 30
        ):
            raise ValueError("Invalid evidence assembly limits")


class EvidenceKind(StrEnum):
    ANCHOR = "anchor"
    NEIGHBOR = "neighbor"


@dataclass(frozen=True, slots=True)
class EvidenceRanking:
    rank: int
    rrf_rank: int
    rrf_score: float
    vector: VectorRank | None
    keyword: KeywordRank | None
    reranker_score: float | None


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    chunk: ChunkEvidence
    kind: EvidenceKind
    anchor_id: UUID
    ranking: EvidenceRanking | None = None

    @property
    def evidence_id(self) -> str:
        return f"ev-{self.chunk.chunk_id}"


@dataclass(frozen=True, slots=True)
class EvidenceResult:
    items: tuple[EvidenceItem, ...]
    serialized: str
    estimated_tokens: int
    mode: RetrievalMode
    warnings: tuple[RetrievalWarning, ...]
    reranked: bool


def serialize_evidence(items: Sequence[EvidenceItem]) -> str:
    return json.dumps(
        [
            {
                "evidence_id": item.evidence_id,
                "chunk_id": str(item.chunk.chunk_id),
                "document_id": str(item.chunk.document_id),
                "version_id": str(item.chunk.version_id),
                "document_name": item.chunk.document_name,
                "section_heading": item.chunk.section_heading,
                "section_path": item.chunk.section_path,
                "page_references": item.chunk.page_references,
                "position": item.chunk.position,
                "content": item.chunk.content,
                "kind": item.kind,
                "anchor_id": str(item.anchor_id),
                "ranking": asdict(item.ranking) if item.ranking is not None else None,
            }
            for item in items
        ],
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def _same_location(first: ChunkEvidence, second: ChunkEvidence) -> bool:
    return (first.document_id, first.version_id, first.position) == (
        second.document_id,
        second.version_id,
        second.position,
    )


def _adjacent(anchor: ChunkEvidence, neighbor: ChunkEvidence) -> bool:
    return (anchor.document_id, anchor.version_id) == (
        neighbor.document_id,
        neighbor.version_id,
    ) and abs(anchor.position - neighbor.position) == 1


class _Budget:
    def __init__(self, tokenizer: EvidenceTokenizer, limit: int) -> None:
        self.items: list[EvidenceItem] = []
        self.serialized = ""
        self.count = 0
        self._tokenizer = tokenizer
        self._limit = limit

    def add(self, item: EvidenceItem) -> bool:
        chunk = item.chunk
        for kept in self.items:
            prior = kept.chunk
            if chunk.chunk_id == prior.chunk_id:
                return False
            span, covered = chunk.source_span, prior.source_span
            if (
                span is not None
                and covered is not None
                and (chunk.document_id, chunk.version_id)
                == (prior.document_id, prior.version_id)
                and covered.start <= span.start < span.end <= covered.end
            ):
                return False
        # Measure the entire payload so token boundaries between items are included.
        serialized = serialize_evidence([*self.items, item])
        cost = self._tokenizer.count(serialized, special_tokens=True)
        if type(cost) is not int or cost < 1:
            raise EvidenceIntegrityError("Invalid evidence token count")
        if cost > self._limit:
            return False
        self.items.append(item)
        self.serialized, self.count = serialized, cost
        return True


def _section(chunk: ChunkEvidence) -> tuple[str, ...]:
    return chunk.section_path or (
        (chunk.section_heading,) if chunk.section_heading else ()
    )


def _ranking(candidate: HybridCandidate) -> EvidenceRanking:
    return EvidenceRanking(
        candidate.rank,
        candidate.rrf_rank,
        candidate.rrf_score,
        candidate.vector,
        candidate.keyword,
        candidate.reranker_score,
    )


class AssembleEvidence:
    def __init__(
        self,
        neighbors: NeighborRepository,
        revalidator: EvidenceRevalidator,
        tokenizer: EvidenceTokenizer,
        limits: EvidenceLimits = EvidenceLimits(),
    ) -> None:
        self._neighbors = neighbors
        self._revalidator = revalidator
        self._tokenizer = tokenizer
        self._limits = limits

    async def execute(
        self, query: HybridQuery, ranked: HybridResult, context: AuthorizationContext
    ) -> EvidenceResult:
        if not isinstance(context, AuthorizationContext):
            raise RetrievalAccessDenied("A verified caller context is required")
        if len(ranked.candidates) > MAX_CANDIDATE_LIMIT:
            raise EvidenceIntegrityError("Too many ranked candidates")
        try:
            async with asyncio.timeout(self._limits.timeout):
                return await self._execute(query.branch_query, ranked, context)
        except (TimeoutError, RetrievalDatabaseUnavailable):
            raise RetrievalUnavailable("Evidence assembly is unavailable") from None

    async def _execute(
        self, query: RetrievalQuery, ranked: HybridResult, context: AuthorizationContext
    ) -> EvidenceResult:
        budget, ranked_by_id = await asyncio.to_thread(self._select, ranked.candidates)
        if budget.items and len(budget.items) < self._limits.chunks:
            adjacent = await self._neighbors.neighbors(
                query, context, tuple(item.chunk.chunk_id for item in budget.items)
            )
            await asyncio.to_thread(self._expand, budget, adjacent, ranked_by_id)
        fresh = await self._revalidator.current(
            query, context, tuple(item.chunk.chunk_id for item in budget.items)
        )
        # A fresh name or other metadata can change the serialized token cost.
        final = await asyncio.to_thread(self._finalize, budget.items, fresh)
        return EvidenceResult(
            tuple(final.items),
            final.serialized,
            final.count,
            ranked.mode,
            ranked.warnings,
            ranked.reranked,
        )

    def _select(
        self, candidates: tuple[HybridCandidate, ...]
    ) -> tuple[_Budget, dict[UUID, HybridCandidate]]:
        budget = _Budget(self._tokenizer, self._limits.tokens)
        unique: dict[UUID, HybridCandidate] = {}
        for item in sorted(
            candidates, key=lambda item: (item.rank, item.evidence.chunk_id)
        ):
            previous = unique.setdefault(item.evidence.chunk_id, item)
            if not _same_location(previous.evidence, item.evidence):
                raise EvidenceIntegrityError("Conflicting ranked chunk identities")
        remaining = list(unique.values())
        sections: set[tuple[UUID, tuple[str, ...]]] = set()
        while remaining and len(budget.items) < self._limits.anchors:
            index = 0
            if len(remaining) > 1:
                first, second = remaining[:2]
                next_section = _section(second.evidence)
                if (
                    (first.evidence.document_id, _section(first.evidence)) in sections
                    and next_section
                    and (second.evidence.document_id, next_section) not in sections
                    and second.rank <= first.rank + 1
                ):
                    index = 1
            candidate = remaining.pop(index)
            chunk = candidate.evidence
            if budget.add(
                EvidenceItem(
                    chunk, EvidenceKind.ANCHOR, chunk.chunk_id, _ranking(candidate)
                )
            ):
                sections.add((chunk.document_id, _section(chunk)))
        return budget, unique

    def _expand(
        self,
        budget: _Budget,
        adjacent: tuple[AdjacentChunk, ...],
        ranked: Mapping[UUID, HybridCandidate],
    ) -> None:
        anchors = {item.chunk.chunk_id: item.chunk for item in budget.items}
        by_anchor: dict[UUID, list[ChunkEvidence]] = {}
        if len(adjacent) > 2 * len(anchors):
            raise EvidenceIntegrityError("Too many adjacent chunks")
        for item in adjacent:
            anchor = anchors.get(item.anchor_id)
            if anchor is None or not _adjacent(anchor, item.chunk):
                raise EvidenceIntegrityError("Invalid adjacent chunk")
            by_anchor.setdefault(item.anchor_id, []).append(item.chunk)
        for anchor_id in anchors:
            for chunk in sorted(
                by_anchor.get(anchor_id, ()),
                key=lambda row: (row.position, row.chunk_id),
            ):
                if len(budget.items) >= self._limits.chunks:
                    return
                original = ranked.get(chunk.chunk_id)
                if original is not None and not _same_location(
                    chunk, original.evidence
                ):
                    raise EvidenceIntegrityError(
                        "Neighbor disagreed with ranked chunk identity"
                    )
                budget.add(
                    EvidenceItem(
                        chunk,
                        EvidenceKind.NEIGHBOR,
                        anchor_id,
                        _ranking(original) if original is not None else None,
                    )
                )

    def _finalize(
        self, items: list[EvidenceItem], fresh: Mapping[UUID, ChunkEvidence]
    ) -> _Budget:
        budget = _Budget(self._tokenizer, self._limits.tokens)
        anchors: dict[UUID, ChunkEvidence] = {}
        for item in items:
            chunk = fresh.get(item.chunk.chunk_id)
            if chunk is None:
                continue
            if chunk.chunk_id != item.chunk.chunk_id or not _same_location(
                chunk, item.chunk
            ):
                raise EvidenceIntegrityError("Revalidation changed chunk identity")
            if item.kind is EvidenceKind.NEIGHBOR:
                anchor = anchors.get(item.anchor_id)
                if anchor is None:
                    continue
                if not _adjacent(anchor, chunk):
                    raise EvidenceIntegrityError("Revalidation changed adjacency")
            if (
                budget.add(replace(item, chunk=chunk))
                and item.kind is EvidenceKind.ANCHOR
            ):
                anchors[chunk.chunk_id] = chunk
        return budget
