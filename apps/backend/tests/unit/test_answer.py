import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from test_prompt import item, result

from contextops.modules.retrieval.answer import AnswerQuestion, AnswerValidationFailed
from contextops.modules.retrieval.application import (
    RetrievalAccessDenied,
    RetrievalDatabaseUnavailable,
)
from contextops.modules.retrieval.domain import (
    HybridQuery,
    RetrievalMode,
    RetrievalWarning,
)
from contextops.modules.retrieval.hybrid import RetrievalUnavailable
from contextops.modules.retrieval.prompt import ABSTENTION, PromptBudget, PromptBuilder
from contextops.shared.database import AuthorizationContext
from contextops.shared.llm.exceptions import InvalidResponse, LLMError, LLMTimeout
from contextops.shared.llm.fake import FakeProvider
from contextops.shared.llm.schemas import LLMResponse

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


FIRST, SECOND = item(1), item(2)
KEY = FIRST.evidence_id
QUERY = HybridQuery("policy?", document_ids=(FIRST.chunk.document_id,))
CALLER = AuthorizationContext(UUID(int=1), UUID(int=2))


def response(text=f"Allowed [{KEY}]", ids=(KEY,), status="ANSWERED", **extra):
    return LLMResponse(
        text=json.dumps(dict(answer_status=status, answer=text, citations=ids, **extra))
    )


def setup_case(*responses, items=(FIRST, SECOND), budget=4000, timeout=120):
    data = replace(
        result(*items),
        mode=RetrievalMode.VECTOR_ONLY,
        warnings=(RetrievalWarning.KEYWORD_UNAVAILABLE,),
    )
    search = Mock(execute=AsyncMock(return_value=data))
    current = Mock(
        current=AsyncMock(return_value={i.chunk.chunk_id: i.chunk for i in items})
    )
    fake = FakeProvider(response())
    provider = Mock(
        generate=AsyncMock(side_effect=list(responses) if responses else fake.generate)
    )
    case = AnswerQuestion(
        search,
        PromptBuilder(budget=PromptBudget(evidence=budget)),
        provider,
        current,
        timeout=timeout,
    )
    return case, search, provider, current


async def test_order_and_scope():
    other = SECOND.evidence_id
    case, search, provider, current = setup_case(
        response(f"Allowed [{other}] and later [{KEY}][{other}]", (KEY, other, KEY))
    )
    answer = await case.execute(QUERY, CALLER, top_k=2)
    search.execute.assert_awaited_once_with(QUERY, CALLER, top_k=2)
    current.current.assert_awaited_once_with(
        QUERY.branch_query, CALLER, (FIRST.chunk.chunk_id, SECOND.chunk.chunk_id)
    )
    assert answer.answer == "Allowed [1] and later [2][1]"
    assert answer.retrieval_mode == RetrievalMode.VECTOR_ONLY
    assert answer.warnings == (RetrievalWarning.KEYWORD_UNAVAILABLE,)
    assert [c.chunk_id for c in answer.citations] == [
        SECOND.chunk.chunk_id,
        FIRST.chunk.chunk_id,
    ]
    assert answer.citations[0].document_name == SECOND.chunk.document_name
    assert answer.citations[0].page_references == SECOND.chunk.page_references
    assert answer.citations[0].document_version_id == SECOND.chunk.version_id
    provider.generate.assert_awaited_once()


async def test_partial_and_abstention():
    for draft, status in [
        (response(f"Allowed [{KEY}]. Missing: dates", status="PARTIAL"), "PARTIAL"),
        (response(ABSTENTION, (), "INSUFFICIENT_EVIDENCE"), "INSUFFICIENT_EVIDENCE"),
    ]:
        case, _, _, current = setup_case(draft)
        answer = await case.execute(QUERY, CALLER)
        assert answer.answer_status == status
        current.current.assert_awaited_once()


@pytest.mark.parametrize("items,budget", [((), 4000), ((FIRST,), 1)])
async def test_no_inference(items, budget):
    case, _, provider, _ = setup_case(items=items, budget=budget)
    answer = await case.execute(QUERY, CALLER)
    assert answer.answer_status == "INSUFFICIENT_EVIDENCE"
    assert not answer.citations and answer.warnings
    provider.generate.assert_not_awaited()


@pytest.mark.parametrize(
    "bad",
    [
        LLMResponse(text="private"),
        LLMResponse(text="{}"),
        response(document_name="private"),
        response(f"[{KEY}]"),
        response("private"),
        response(ids=()),
        response(status="PARTIAL"),
        response(status="INSUFFICIENT_EVIDENCE"),
        response("private", (), "INSUFFICIENT_EVIDENCE"),
        response(f"private [{KEY}] Missing: date"),
        response(f"private [{KEY}][1]"),
        response(f"private [{SECOND.evidence_id}]"),
        response("private [ev-dead]", ("ev-dead",)),
        response(status="INVALID"),
        InvalidResponse("private"),
    ],
)
async def test_exhausted(bad, caplog):
    case, _, provider, _ = setup_case(bad, bad)
    with pytest.raises(AnswerValidationFailed) as exc:
        await case.execute(QUERY, CALLER)
    assert provider.generate.await_count == 2
    assert "private" not in str(exc.value) + caplog.text
    assert exc.value.__context__ is None


async def test_trimmed_id_repaired():
    case, search, provider, current = setup_case(
        response(f"private [{SECOND.evidence_id}]", (SECOND.evidence_id,)),
        response(),
        budget=600,
    )
    answer = await case.execute(QUERY, CALLER)
    assert answer.answer == "Allowed [1]"
    first, repair = [call.args[0] for call in provider.generate.await_args_list]
    assert first.messages[1] == repair.messages[1]
    assert first.messages[0] != repair.messages[0]
    assert first.context_window == repair.context_window
    assert "private" not in repr(repair) and SECOND.evidence_id not in repr(repair)
    assert current.current.await_count == 2
    search.execute.assert_awaited_once()


@pytest.mark.parametrize(
    "failure", [LLMError("private"), LLMTimeout("private"), asyncio.CancelledError()]
)
async def test_provider_errors(failure, caplog):
    case, _, provider, _ = setup_case(failure)
    with pytest.raises(type(failure)) as exc:
        await case.execute(QUERY, CALLER)
    assert "private" not in str(exc.value) + caplog.text
    provider.generate.assert_awaited_once()


async def test_deadline_during_repair():
    case, _, provider, _ = setup_case(timeout=0.05)

    async def slow(request):
        if provider.generate.await_count == 1:
            return LLMResponse(text="bad")
        await asyncio.Event().wait()

    provider.generate.side_effect = slow
    with pytest.raises(LLMTimeout):
        await case.execute(QUERY, CALLER)
    assert provider.generate.await_count == 2


@pytest.mark.parametrize("change", ["revoked", "version", "database"])
async def test_uncited_evidence_changes(change):
    case, _, provider, current = setup_case()

    async def generate(request):
        fresh = current.current.return_value
        chunk = SECOND.chunk
        if change == "revoked":
            del fresh[chunk.chunk_id]
        elif change == "version":
            fresh[chunk.chunk_id] = replace(chunk, version_id=UUID(int=999))
        else:
            current.current.side_effect = RetrievalDatabaseUnavailable("private")
        return response()

    provider.generate.side_effect = generate
    with pytest.raises(
        RetrievalUnavailable if change == "database" else RetrievalAccessDenied
    ) as exc:
        await case.execute(QUERY, CALLER)
    assert "Allowed" not in str(exc.value)
    provider.generate.assert_awaited_once()


async def test_revocation_blocks_repair():
    case, _, provider, current = setup_case(InvalidResponse("private"), response())
    current.current.return_value = {}
    with pytest.raises(RetrievalAccessDenied):
        await case.execute(QUERY, CALLER)
    provider.generate.assert_awaited_once()


async def test_malformed_json_repaired():
    case, _, provider, _ = setup_case(LLMResponse(text="private"), response())
    assert (await case.execute(QUERY, CALLER)).answer == "Allowed [1]"
    assert provider.generate.await_count == 2
