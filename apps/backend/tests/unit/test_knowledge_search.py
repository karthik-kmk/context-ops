from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from contextops.modules.retrieval.domain import (
    HybridQuery,
    HybridResult,
    InvalidQuery,
    RetrievalMode,
)
from contextops.modules.retrieval.search import KnowledgeSearch
from contextops.shared.database import AuthorizationContext


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize("counts, reranker", [([513], False), ([512, 509], True)])
async def test_explicit_token_limits_reject_before_inference(counts, reranker):
    pipeline = Mock(execute=AsyncMock())
    service = KnowledgeSearch(
        pipeline,
        Mock(),
        Mock(),
        Mock(count=Mock(side_effect=counts)),
        reranker_enabled=reranker,
    )
    with pytest.raises(InvalidQuery, match="token limit"):
        await service.execute(
            HybridQuery("fixture"), AuthorizationContext(uuid4(), uuid4()), top_k=5
        )
    pipeline.execute.assert_not_awaited()


@pytest.mark.anyio
async def test_token_boundaries_and_empty_success():
    pipeline = Mock(
        execute=AsyncMock(return_value=HybridResult((), RetrievalMode.HYBRID, ()))
    )
    revalidator = Mock(current=AsyncMock(return_value={}))
    service = KnowledgeSearch(
        pipeline,
        Mock(),
        revalidator,
        Mock(count=Mock(side_effect=[512, 508])),
        reranker_enabled=True,
    )
    query = HybridQuery("fixture")
    actor = AuthorizationContext(uuid4(), uuid4())
    result = await service.execute(query, actor, top_k=20)
    assert result.items == () and result.mode is RetrievalMode.HYBRID
    pipeline.execute.assert_awaited_once_with(query, actor)
    revalidator.current.assert_awaited_once_with(query.branch_query, actor, ())
