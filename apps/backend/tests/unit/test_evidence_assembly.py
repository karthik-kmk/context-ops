import asyncio
import json
from dataclasses import replace
from threading import Event
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest

from contextops.modules.retrieval.application import RetrievalAccessDenied
from contextops.modules.retrieval.domain import (
    ChunkEvidence,
    HybridCandidate,
    HybridQuery,
    HybridResult,
    RetrievalMode,
    RetrievalWarning,
    SourceSpan,
    VectorRank,
)
from contextops.modules.retrieval.evidence import (
    AdjacentChunk,
    AssembleEvidence,
    EvidenceIntegrityError,
    EvidenceKind,
    EvidenceLimits,
)
from contextops.modules.retrieval.hybrid import RetrievalUnavailable
from contextops.modules.retrieval.search import KnowledgeSearch
from contextops.shared.database import AuthorizationContext

CALLER = AuthorizationContext(uuid4(), uuid4())
QUERY = HybridQuery("fixture")


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Characters:
    def count(self, text, *, special_tokens=False):
        return len(text) + (2 if special_tokens else 0)


def chunk(
    index,
    *,
    doc=100,
    version=101,
    section="Safety",
    content="Fixture evidence",
    span=None,
):
    return ChunkEvidence(
        UUID(int=index),
        UUID(int=doc),
        UUID(int=version),
        "Synthetic document",
        content,
        section,
        (section,),
        (),
        index,
        source_span=span,
    )


def ranked(*chunks):
    return HybridResult(
        tuple(
            HybridCandidate(
                row, rank, 1 / (60 + rank), VectorRank(rank, 0.8), None, rank
            )
            for rank, row in enumerate(chunks, 1)
        ),
        RetrievalMode.VECTOR_ONLY,
        (RetrievalWarning.KEYWORD_UNAVAILABLE,),
    )


def adapters(chunks, rows=()):
    return Mock(neighbors=AsyncMock(return_value=rows)), Mock(
        current=AsyncMock(return_value={item.chunk_id: item for item in chunks})
    )


@pytest.mark.anyio
async def test_search_applies_evidence_budget_below_requested_top_k():
    first = chunk(1, content="a" * 2_000)
    second = chunk(2, section="Tools", content="b" * 2_000)
    neighbors, current = adapters((first, second))
    retrieval = Mock(execute=AsyncMock(return_value=ranked(first, second)))
    search = KnowledgeSearch(
        retrieval, neighbors, current, Characters(), reranker_enabled=False
    )

    result = await search.execute(QUERY, CALLER, top_k=2)

    assert [item.chunk for item in result.items] == [first]
    assert result.estimated_tokens <= 4_000


@pytest.mark.anyio
async def test_deterministic_diversity_without_demotion_of_best_and_duplicate_anchors():
    first, repeat, diverse = chunk(1), chunk(2), chunk(3, section="Tools")
    ranking = ranked(first, repeat, diverse)
    best = replace(ranking.candidates[0], reranker_score=3.25)
    ranking = replace(
        ranking,
        reranked=True,
        candidates=(
            ranking.candidates[2],
            best,
            ranking.candidates[1],
            best,
        ),
    )
    neighbors, current = adapters((first, repeat, diverse))
    result = await AssembleEvidence(
        neighbors, current, Characters(), EvidenceLimits(2, 2)
    ).execute(QUERY, ranking, CALLER)
    assert [item.chunk for item in result.items] == [first, diverse]
    assert [item.ranking.rank for item in result.items] == [1, 3]
    assert result.reranked and result.items[0].ranking.reranker_score == 3.25
    neighbors.neighbors.assert_not_awaited()


@pytest.mark.anyio
async def test_neighbor_deduplication_anchor_priority_and_fallback_signals():
    left, first, common, second, right = (chunk(index) for index in range(1, 6))
    rows = (
        AdjacentChunk(second.chunk_id, common),
        AdjacentChunk(first.chunk_id, common),
        AdjacentChunk(second.chunk_id, right),
        AdjacentChunk(first.chunk_id, left),
    )
    neighbors, current = adapters((left, first, common, second, right), rows)
    result = await AssembleEvidence(
        neighbors, current, Characters(), EvidenceLimits(2, 4)
    ).execute(QUERY, ranked(first, second), CALLER)
    assert [item.chunk for item in result.items] == [first, second, left, common]
    assert result.mode is RetrievalMode.VECTOR_ONLY
    assert result.warnings == (RetrievalWarning.KEYWORD_UNAVAILABLE,)
    assert result.items[-1].kind is EvidenceKind.NEIGHBOR
    assert (
        result.items[-1].anchor_id == first.chunk_id
        and result.items[-1].ranking is None
    )
    assert result.items[0].ranking.vector == VectorRank(1, 0.8)
    assert [item["ranking"] for item in json.loads(result.serialized)][-2:] == [
        None,
        None,
    ]
    neighbors.neighbors.assert_awaited_once_with(
        QUERY.branch_query, CALLER, (first.chunk_id, second.chunk_id)
    )
    also_ranked = await AssembleEvidence(
        neighbors, current, Characters(), EvidenceLimits(2, 4)
    ).execute(QUERY, ranked(first, second, common), CALLER)
    assert also_ranked.items[-1].kind is EvidenceKind.NEIGHBOR
    assert also_ranked.items[-1].ranking.vector == VectorRank(3, 0.8)


@pytest.mark.anyio
async def test_overlap_requires_reliable_containment_and_preserves_distinct_text():
    containing = chunk(1, span=SourceSpan(0, 100))
    contained = chunk(2, span=SourceSpan(20, 40))
    partially_overlapping = chunk(3, span=SourceSpan(80, 120))
    unknown = chunk(4)
    another_source = chunk(5, doc=110, version=111, span=SourceSpan(20, 40))
    rows = (containing, contained, partially_overlapping, unknown, another_source)
    neighbors, current = adapters(rows)
    result = await AssembleEvidence(neighbors, current, Characters()).execute(
        QUERY, ranked(*rows), CALLER
    )
    assert [item.chunk for item in result.items] == [
        containing,
        partially_overlapping,
        another_source,
        unknown,
    ]
    assert "source_span" not in result.serialized


@pytest.mark.anyio
async def test_exact_budget_unicode_unknown_pages_and_oversized_candidates():
    small = chunk(2, content="Résumé 中文 🧪")
    big = chunk(1, content="x" * 5000)
    neighbors, current = adapters((small, big))
    first = await AssembleEvidence(neighbors, current, Characters()).execute(
        QUERY, ranked(big, small), CALLER
    )
    assert [item.chunk for item in first.items] == [small]
    limits = EvidenceLimits(tokens=first.estimated_tokens)
    exact = await AssembleEvidence(neighbors, current, Characters(), limits).execute(
        QUERY, ranked(big, small), CALLER
    )
    assert exact.estimated_tokens == Characters().count(
        exact.serialized, special_tokens=True
    )
    assert json.loads(exact.serialized)[0]["content"] == small.content
    assert json.loads(exact.serialized)[0]["page_references"] == []
    assert exact.items[0].evidence_id == first.items[0].evidence_id
    empty = await AssembleEvidence(
        neighbors, current, Characters(), replace(limits, tokens=limits.tokens - 1)
    ).execute(QUERY, ranked(big, small), CALLER)
    assert (empty.items, empty.serialized, empty.estimated_tokens) == ((), "", 0)


@pytest.mark.anyio
async def test_stale_anchor_or_growth_removes_its_dependent_neighbors():
    anchor, neighbor = chunk(1), chunk(2)
    neighbors, current = adapters(
        (anchor, neighbor), (AdjacentChunk(anchor.chunk_id, neighbor),)
    )
    current.current.return_value = {neighbor.chunk_id: neighbor}
    search = AssembleEvidence(neighbors, current, Characters())
    assert not (await search.execute(QUERY, ranked(anchor), CALLER)).items
    current.current.return_value[anchor.chunk_id] = replace(
        anchor, document_name="x" * 5000
    )
    assert not (await search.execute(QUERY, ranked(anchor), CALLER)).items
    current.current.side_effect = RetrievalAccessDenied()
    with pytest.raises(RetrievalAccessDenied):
        await search.execute(QUERY, ranked(anchor), CALLER)
    with pytest.raises(RetrievalAccessDenied):
        await search.execute(QUERY, ranked(), CALLER)


@pytest.mark.anyio
async def test_neighbor_integrity_and_ranked_scope_fail_closed():
    anchor, foreign = chunk(1), chunk(2, version=999)
    neighbors, current = adapters(
        (anchor, foreign), (AdjacentChunk(anchor.chunk_id, foreign),)
    )
    with pytest.raises(EvidenceIntegrityError):
        await AssembleEvidence(neighbors, current, Characters()).execute(
            QUERY, ranked(anchor), CALLER
        )
    current.current.assert_not_awaited()
    with pytest.raises(RetrievalAccessDenied):
        await AssembleEvidence(neighbors, current, Characters()).execute(
            QUERY, ranked(anchor), None
        )


@pytest.mark.anyio
async def test_timeout_and_cancellation_during_neighbor_read():
    started, stopped = asyncio.Event(), asyncio.Event()

    async def wait(*_):
        try:
            started.set()
            await asyncio.Future()
        finally:
            stopped.set()

    anchor = chunk(1)
    neighbors = Mock(neighbors=wait)
    current = Mock(current=AsyncMock())
    search = AssembleEvidence(neighbors, current, Characters())
    call = asyncio.create_task(search.execute(QUERY, ranked(anchor), CALLER))
    await started.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert stopped.is_set()
    current.current.assert_not_awaited()
    with pytest.raises(RetrievalUnavailable):
        await AssembleEvidence(
            neighbors, current, Characters(), EvidenceLimits(timeout=0.05)
        ).execute(QUERY, ranked(anchor), CALLER)


@pytest.mark.anyio
async def test_tokenization_runs_off_event_loop_and_cancellation_never_returns_evidence():
    started, stop = Event(), Event()

    class Slow(Characters):
        def count(self, text, *, special_tokens=False):
            started.set()
            assert stop.wait(5)
            return super().count(text, special_tokens=special_tokens)

    anchor = chunk(1)
    neighbors, current = adapters((anchor,))
    call = asyncio.create_task(
        AssembleEvidence(neighbors, current, Slow()).execute(
            QUERY, ranked(anchor), CALLER
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
    finally:
        stop.set()
    current.current.assert_not_awaited()
