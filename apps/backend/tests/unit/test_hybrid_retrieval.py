import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError

from contextops.modules.retrieval.application import (
    RetrievalAccessDenied,
    RetrievalDatabaseError,
    RetrievalDatabaseUnavailable,
)
from contextops.modules.retrieval.domain import (
    EvidenceCandidate,
    HybridQuery,
    InvalidQuery,
    KeywordCandidate,
    RetrievalMode,
    RetrievalWarning,
    Visibility,
)
from contextops.modules.retrieval.hybrid import (
    RetrievalDeadlines,
    RetrievalUnavailable,
    RetrieveKnowledge,
    fuse,
)
from contextops.modules.retrieval.postgres import PostgresKeywordRepository
from contextops.modules.retrieval.reranking import (
    RerankerIntegrityError,
    RerankerOutputError,
    RerankerUnavailable,
    RerankPassage,
)
from contextops.shared.database import AuthorizationContext
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode

CALLER = AuthorizationContext(uuid4(), uuid4())


@pytest.mark.anyio
async def test_cancelled_reranking_propagates_without_returning_fallback():
    started, stopped = asyncio.Event(), asyncio.Event()
    row = vector()
    current = Mock(current=AsyncMock(return_value={row.chunk_id: row}))

    async def score(*_):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    retrieval = RetrieveKnowledge(
        Mock(execute=AsyncMock(return_value=(row,))),
        Mock(execute=AsyncMock(return_value=())),
        current,
        reranker=Mock(score=score),
    )
    operation = asyncio.create_task(retrieval.execute(HybridQuery("query"), CALLER))
    await started.wait()
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert stopped.is_set()
    assert current.current.await_count == 1


@pytest.mark.anyio
async def test_rerank_uses_original_query_breaks_ties_and_retains_rank_signals():
    v = tuple(vector(i, i) for i in range(1, 4))
    k = (keyword(),)
    fresh = {row.chunk_id: row for row in v}
    current = Mock(current=AsyncMock(return_value=fresh))
    reranker = Mock(score=AsyncMock(return_value=(0.1, 2.0, 2.0)))
    use_case = RetrieveKnowledge(
        Mock(execute=AsyncMock(return_value=v)),
        Mock(execute=AsyncMock(return_value=k)),
        current,
        reranker=reranker,
    )
    result = await use_case.execute(HybridQuery(" original query ", limit=2), CALLER)
    assert [item.evidence.chunk_id for item in result.candidates] == [
        v[1].chunk_id,
        v[2].chunk_id,
    ]
    assert [item.rrf_rank for item in result.candidates] == [2, 3]
    assert [item.rank for item in result.candidates] == [1, 2]
    assert [item.rrf_score for item in result.candidates] == [1 / 62, 1 / 63]
    assert [item.reranker_score for item in result.candidates] == [2.0, 2.0]
    assert result.reranked and result.mode is RetrievalMode.HYBRID
    reranker.score.assert_awaited_once_with(
        " original query ", (RerankPassage("Heading", "Evidence"),) * 3
    )
    assert current.current.await_count == 2


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure", ["missing", "timeout", "integrity", "unexpected", "bad_output", "empty"]
)
async def test_rerank_failure_classification(failure):
    v = (vector(),) if failure != "empty" else ()
    current = Mock(current=AsyncMock(return_value={item.chunk_id: item for item in v}))
    stopped = asyncio.Event()

    async def score(*_):
        if failure == "missing":
            raise RerankerUnavailable
        if failure == "integrity":
            raise RerankerIntegrityError
        if failure == "unexpected":
            raise TypeError
        if failure == "bad_output":
            return (float("nan"),)
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    reranker = Mock(score=AsyncMock(side_effect=score))
    use_case = RetrieveKnowledge(
        Mock(execute=AsyncMock(return_value=v)),
        Mock(execute=AsyncMock(return_value=())),
        current,
        RetrievalDeadlines(1, 1, 1, 0.02),
        reranker=reranker,
    )
    fatal = {
        "integrity": RerankerIntegrityError,
        "unexpected": TypeError,
        "bad_output": RerankerOutputError,
    }
    if failure in fatal:
        with pytest.raises(fatal[failure]):
            await use_case.execute(HybridQuery("query"), CALLER)
        assert current.current.await_count == 1
        return
    result = await use_case.execute(HybridQuery("query"), CALLER)
    assert not result.reranked
    if failure == "empty":
        assert not result.candidates and not result.warnings
        reranker.score.assert_not_awaited()
    else:
        expected = (
            RetrievalWarning.RERANKER_TIMEOUT
            if failure == "timeout"
            else RetrievalWarning.RERANKER_UNAVAILABLE
        )
        assert result.warnings == (expected,)
        assert result.candidates[0].reranker_score is None
        assert current.current.await_count == 2
        if failure == "timeout":
            assert stopped.is_set()


@pytest.fixture
def anyio_backend():
    return "asyncio"


def vector(index=1, rank=1):
    return EvidenceCandidate(
        UUID(int=index),
        UUID(int=100),
        UUID(int=101),
        "Fixture",
        "Evidence",
        "Heading",
        ("Heading",),
        (2,),
        index,
        rank,
        0.8,
    )


def keyword(index=1, rank=1):
    return KeywordCandidate(
        UUID(int=index),
        UUID(int=100),
        UUID(int=101),
        "Fixture",
        "Evidence",
        "Heading",
        ("Heading",),
        (2,),
        index,
        rank,
        0.4,
    )


def test_rrf_overlap_duplicates_original_scores_and_ties():
    one, two, three = vector(), vector(2, 2), keyword(3, 2)
    rows = fuse(
        [two, replace(one, rank=8), one], [keyword(), three, replace(three, rank=7)]
    )
    assert [row.evidence.chunk_id for row in rows] == [UUID(int=i) for i in (1, 2, 3)]
    assert [row.rank for row in rows] == [1, 2, 3]
    assert [row.rrf_score for row in rows] == [2 / 61, 1 / 62, 1 / 62]
    assert rows[0].evidence == one
    assert (rows[0].vector.rank, rows[0].vector.cosine_similarity) == (1, 0.8)
    assert (rows[0].keyword.rank, rows[0].keyword.keyword_score) == (1, 0.4)
    assert rows[1].keyword is None and rows[2].vector is None
    assert fuse([], []) == ()
    assert (
        len(
            fuse(
                [vector(i, i) for i in range(1, 21)],
                [keyword(i, i - 20) for i in range(21, 41)],
            )
        )
        == 20
    )
    with pytest.raises(ValueError):
        fuse([one], [replace(keyword(), version_id=uuid4())])
    with pytest.raises(ValueError):
        fuse([replace(one, rank=0)], [])


@pytest.mark.parametrize(
    "fields",
    [
        {"text": " "},
        {"text": "x" * 2001},
        {"limit": 0},
        {"limit": 21},
        {"document_ids": (uuid4(),) * 51},
    ],
)
def test_invalid_request(fields):
    with pytest.raises(InvalidQuery):
        HybridQuery(**({"text": "find evidence"} | fields))


@pytest.mark.anyio
async def test_branches_overlap_share_filters_and_use_current_metadata():
    v_started, k_started = asyncio.Event(), asyncio.Event()
    query = HybridQuery("find evidence", Visibility.PRIVATE, (UUID(int=100),), 1)

    async def v_call(branch, context):
        assert context is CALLER
        assert (branch.text, branch.visibility, branch.document_ids, branch.limit) == (
            query.text,
            query.visibility,
            query.document_ids,
            20,
        )
        v_started.set()
        await k_started.wait()
        return (vector(), vector(2, 2))

    async def k_call(branch, context):
        assert branch is query.branch_query and context is CALLER
        k_started.set()
        await v_started.wait()
        return (keyword(),)

    fresh = replace(vector(2, 2), document_name="Fresh name")
    check = Mock(current=AsyncMock(return_value={fresh.chunk_id: fresh}))
    retrieval = RetrieveKnowledge(Mock(execute=v_call), Mock(execute=k_call), check)
    with pytest.raises(RetrievalAccessDenied):
        await retrieval.execute(query, None)
    check.current.assert_not_awaited()
    async with asyncio.timeout(2):
        result = await retrieval.execute(query, CALLER)
    check.current.assert_awaited_once_with(
        query.branch_query, CALLER, (UUID(int=1), UUID(int=2))
    )
    assert result.mode is RetrievalMode.HYBRID and result.warnings == ()
    assert result.candidates[0].evidence.document_name == "Fresh name"
    assert result.candidates[0].rank == 1 and result.candidates[0].vector.rank == 2


@pytest.mark.anyio
@pytest.mark.parametrize("branch", ["vector", "keyword"])
async def test_one_unavailable_branch_keeps_successful_empty_results(branch):
    v = Mock(execute=AsyncMock(return_value=()))
    k = Mock(execute=AsyncMock(return_value=()))
    if branch == "vector":
        v.execute.side_effect = EmbeddingError(EmbeddingErrorCode.MODEL_UNAVAILABLE)
        mode, warning = RetrievalMode.KEYWORD_ONLY, RetrievalWarning.VECTOR_UNAVAILABLE
    else:
        k.execute.side_effect = RetrievalDatabaseUnavailable()
        mode, warning = RetrievalMode.VECTOR_ONLY, RetrievalWarning.KEYWORD_UNAVAILABLE
    check = Mock(current=AsyncMock(return_value={}))
    result = await RetrieveKnowledge(v, k, check).execute(HybridQuery("search"), CALLER)
    assert (result.mode, result.warnings, result.candidates) == (mode, (warning,), ())
    check.current.assert_awaited_once()


@pytest.mark.anyio
async def test_empty_successful_branches_and_both_unavailable_are_distinct():
    v = Mock(execute=AsyncMock(return_value=()))
    k = Mock(execute=AsyncMock(return_value=()))
    check = Mock(current=AsyncMock(return_value={}))
    use_case = RetrieveKnowledge(v, k, check)
    result = await use_case.execute(HybridQuery("search"), CALLER)
    assert (result.mode, result.warnings, result.candidates) == (
        RetrievalMode.HYBRID,
        (),
        (),
    )
    v.execute.side_effect = k.execute.side_effect = RetrievalDatabaseUnavailable()
    with pytest.raises(RetrievalUnavailable):
        await use_case.execute(HybridQuery("search"), CALLER)
    check.current.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error",
    [
        RetrievalAccessDenied(),
        RetrievalDatabaseError(),
        ValueError("integrity"),
        EmbeddingError(EmbeddingErrorCode.INVALID_INPUT),
        EmbeddingError(EmbeddingErrorCode.INPUT_TOO_LARGE),
        EmbeddingError(EmbeddingErrorCode.INVALID_OUTPUT),
        EmbeddingError(EmbeddingErrorCode.MODEL_INTEGRITY_FAILED),
    ],
)
async def test_fatal_failure_cancels_and_awaits_sibling(error):
    started, stopped = asyncio.Event(), asyncio.Event()

    async def fail(*_):
        await started.wait()
        raise error

    async def block(*_):
        try:
            started.set()
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            stopped.set()

    check = Mock(current=AsyncMock())
    search = RetrieveKnowledge(Mock(execute=fail), Mock(execute=block), check)
    with pytest.raises(type(error)):
        await search.execute(HybridQuery("search"), CALLER)
    assert stopped.is_set()
    check.current.assert_not_awaited()


@pytest.mark.anyio
async def test_branch_timeout_and_revalidation_timeout():
    finished = asyncio.Event()

    async def block(*_):
        try:
            await asyncio.Future()
        finally:
            finished.set()

    query = HybridQuery("search")
    v = Mock(execute=block)
    k = Mock(execute=AsyncMock(return_value=()))
    check = Mock(current=AsyncMock(return_value={}))
    search = RetrieveKnowledge(v, k, check, RetrievalDeadlines(0.02, 1, 1))
    assert (await search.execute(query, CALLER)).mode is RetrievalMode.KEYWORD_ONLY
    assert finished.is_set()
    check.current.side_effect = block
    search = RetrieveKnowledge(v, k, check, RetrievalDeadlines(0.02, 0.1, 0.1))
    with pytest.raises(RetrievalUnavailable):
        await search.execute(query, CALLER)


@pytest.mark.anyio
async def test_caller_cancellation_releases_both_branches():
    v_started, k_started = asyncio.Event(), asyncio.Event()
    cleaning, release = asyncio.Event(), asyncio.Event()
    stopped = []

    async def block(event):
        event.set()
        try:
            await asyncio.Future()
        finally:
            if event is v_started:
                cleaning.set()
                await release.wait()
            stopped.append(event)

    check = Mock(current=AsyncMock())
    search = RetrieveKnowledge(
        Mock(execute=lambda *_: block(v_started)),
        Mock(execute=lambda *_: block(k_started)),
        check,
    )
    run = asyncio.create_task(search.execute(HybridQuery("search"), CALLER))
    await v_started.wait()
    await k_started.wait()
    run.cancel()
    await cleaning.wait()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert set(stopped) == {v_started, k_started}
    check.current.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "state, expected",
    [
        ("57014", RetrievalDatabaseUnavailable),
        ("08006", RetrievalDatabaseUnavailable),
        ("42501", RetrievalAccessDenied),
        ("42883", RetrievalDatabaseError),
    ],
)
async def test_postgres_maps_only_classified_failures_to_availability(state, expected):
    class DatabaseFailure(Exception):
        sqlstate = state

    error = (
        OperationalError("private SQL", {}, DatabaseFailure())
        if state.startswith("08")
        else DBAPIError("private SQL", {}, DatabaseFailure())
    )

    @asynccontextmanager
    async def scoped(_):
        yield Mock(execute=AsyncMock(side_effect=error))

    repo = PostgresKeywordRepository(Mock(authenticated=scoped))
    with pytest.raises(expected) as caught:
        await repo.search(HybridQuery("search").branch_query, CALLER)
    assert type(caught.value) is expected and "private" not in str(caught.value)
