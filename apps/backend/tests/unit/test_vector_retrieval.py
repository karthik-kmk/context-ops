from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from contextops.modules.documents.bge_embedding import BGE_MODEL
from contextops.modules.retrieval.application import (
    RetrievalAccessDenied,
    RetrievalDatabaseError,
    RetrieveVectorEvidence,
)
from contextops.modules.retrieval.domain import (
    EvidenceCandidate,
    InvalidQuery,
    VectorQuery,
    Visibility,
)
from contextops.modules.retrieval.postgres import PostgresVectorRepository
from contextops.shared.database import AuthorizationContext
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode

VECTOR = (1.0,) + (0.0,) * 383
CALLER = AuthorizationContext(uuid4(), uuid4())


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize(
    "attrs",
    [
        {"text": ""},
        {"text": "   "},
        {"text": "x" * 2001},
        {"limit": 0},
        {"limit": 21},
        {"limit": True},
        {"document_ids": (uuid4(),) * 51},
        {"document_ids": ("invalid",)},
        {"visibility": "PRIVATE"},
    ],
)
def test_query_bounds(attrs):
    with pytest.raises(InvalidQuery):
        VectorQuery(**({"text": "query"} | attrs))


@pytest.mark.anyio
async def test_query_embedding_and_filters_are_forwarded():
    embedder = Mock(identity=BGE_MODEL, embed_query=AsyncMock(return_value=VECTOR))
    repo = Mock(search=AsyncMock(return_value=()))
    query = VectorQuery(" preserve input ", Visibility.PRIVATE, (uuid4(),), 1)
    assert VectorQuery("x" * 2000).limit == 20
    assert await RetrieveVectorEvidence(embedder, repo).execute(query, CALLER) == ()
    embedder.embed_query.assert_awaited_once_with(query.text)
    repo.search.assert_awaited_once_with(query, CALLER, VECTOR, BGE_MODEL)
    first = EvidenceCandidate(
        uuid4(),
        uuid4(),
        uuid4(),
        "Report",
        "Evidence",
        "Section",
        ("Section",),
        (1,),
        0,
        1,
        1.0,
    )
    second = replace(first, chunk_id=uuid4(), position=1, rank=2)
    repo.search.return_value = (first, second)
    assert await RetrieveVectorEvidence(embedder, repo).execute(query, CALLER) == (
        first,
        second,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "vector",
    [
        VECTOR[:-1],
        (0.0,) * 384,
        (float("nan"),) + VECTOR[1:],
        (float("inf"),) + VECTOR[1:],
        (2.0,) + VECTOR[1:],
    ],
)
async def test_invalid_embedding_never_hits_database(vector):
    embedder = Mock(identity=BGE_MODEL, embed_query=AsyncMock(return_value=vector))
    repo = Mock(search=AsyncMock())
    with pytest.raises(EmbeddingError) as caught:
        await RetrieveVectorEvidence(embedder, repo).execute(
            VectorQuery("query"), CALLER
        )
    assert caught.value.code is EmbeddingErrorCode.INVALID_OUTPUT
    repo.search.assert_not_awaited()


@pytest.mark.anyio
async def test_typed_errors():
    embedder = Mock(
        identity=BGE_MODEL,
        embed_query=AsyncMock(
            side_effect=EmbeddingError(EmbeddingErrorCode.INPUT_TOO_LARGE)
        ),
    )
    repo = Mock(search=AsyncMock(side_effect=RetrievalDatabaseError()))
    use_case = RetrieveVectorEvidence(embedder, repo)
    with pytest.raises(RetrievalAccessDenied):
        await use_case.execute(VectorQuery("query"), None)
    embedder.embed_query.assert_not_awaited()
    with pytest.raises(EmbeddingError) as caught:
        await use_case.execute(VectorQuery("query"), CALLER)
    assert caught.value.code is EmbeddingErrorCode.INPUT_TOO_LARGE
    repo.search.assert_not_awaited()
    embedder.embed_query.side_effect = None
    embedder.embed_query.return_value = VECTOR
    with pytest.raises(RetrievalDatabaseError):
        await use_case.execute(VectorQuery("query"), CALLER)


@pytest.mark.anyio
async def test_repository_reports_safe_database_failure():
    @asynccontextmanager
    async def authenticated(_):
        yield Mock(
            execute=AsyncMock(side_effect=SQLAlchemyError("private database details"))
        )

    repo = PostgresVectorRepository(Mock(authenticated=authenticated))
    with pytest.raises(RetrievalDatabaseError, match="^Vector search is unavailable$"):
        await repo.search(VectorQuery("query"), CALLER, VECTOR, BGE_MODEL)
