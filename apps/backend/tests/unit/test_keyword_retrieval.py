from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from contextops.modules.retrieval.application import (
    RetrievalAccessDenied,
    RetrievalDatabaseError,
    RetrieveKeywordEvidence,
)
from contextops.modules.retrieval.domain import InvalidQuery, KeywordQuery, Visibility
from contextops.modules.retrieval.postgres import PostgresKeywordRepository
from contextops.shared.database import AuthorizationContext

CALLER = AuthorizationContext(uuid4(), uuid4())


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize(
    "fields",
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
def test_keyword_query_bounds(fields):
    with pytest.raises(InvalidQuery):
        KeywordQuery(**({"text": "fixture"} | fields))


@pytest.mark.anyio
async def test_keyword_forwards_filters_and_returns_empty_without_embedding():
    repository = Mock(search=AsyncMock(return_value=()))
    use_case = RetrieveKeywordEvidence(repository)
    query = KeywordQuery(' "forklift inspection" ', Visibility.PRIVATE, (uuid4(),), 1)
    assert KeywordQuery("x" * 2000).limit == 20
    with pytest.raises(RetrievalAccessDenied):
        await use_case.execute(query, None)
    repository.search.assert_not_awaited()
    assert await use_case.execute(query, CALLER) == ()
    repository.search.assert_awaited_once_with(query, CALLER)


@pytest.mark.anyio
async def test_keyword_database_error_is_typed_and_sanitized():
    @asynccontextmanager
    async def authenticated(_):
        yield Mock(execute=AsyncMock(side_effect=SQLAlchemyError("private details")))

    repository = PostgresKeywordRepository(Mock(authenticated=authenticated))
    use_case = RetrieveKeywordEvidence(repository)
    with pytest.raises(RetrievalDatabaseError, match="^Keyword search is unavailable$"):
        await use_case.execute(KeywordQuery("fixture"), CALLER)
