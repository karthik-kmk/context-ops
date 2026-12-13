import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database
from test_database import pytestmark as database_mark
from test_vector_retrieval_pg import ADMIN, INACTIVE
from test_vector_retrieval_pg import anyio_backend as anyio_backend
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.agent.conversation import ConversationalAnswer, QueryResolver
from contextops.modules.agent.domain import Citation, Source
from contextops.modules.agent.postgres import PostgresChatRepository
from contextops.modules.retrieval.prompt import HistoryTurn, PromptBuilder
from contextops.shared.config import WorkerSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.llm.exceptions import LLMTimeout
from contextops.shared.llm.schemas import LLMResponse

pytestmark = [database_mark, pytest.mark.anyio]


def repository(session):
    return PostgresChatRepository(session, b"fixture")


async def test_private_history_and_pagination():
    async with database(pool_size=2) as uow:
        async with uow.authenticated(EMPLOYEE_A) as session:
            repo = repository(session)
            prefix = str(uuid4())
            chats = [await repo.create("AGENT", prefix) for _ in range(3)]
            first = await repo.list(q=prefix, mode="AGENT", limit=2)
            assert first.next_cursor
            second = await repo.list(
                q=prefix, mode="AGENT", limit=2, cursor=first.next_cursor
            )
            assert first.items + second.items == tuple(
                sorted(chats, key=lambda c: c.id, reverse=True)
            )
            assert not second.next_cursor
            chat = await repo.create("KNOWLEDGE")
            await repo.append_user(chat.id, "First   question", uuid4())
            assert (await repo.get(chat.id)).title == "First question"
            await repo.rename(chat.id, "Renamed")

        async def append():
            async with uow.authenticated(EMPLOYEE_A) as session:
                return await repository(session).append_user(chat.id, "Next", uuid4())

        assert sorted(
            m.sequence_number for m in await asyncio.gather(append(), append())
        ) == [2, 3]
        with pytest.raises(RuntimeError):
            async with uow.authenticated(EMPLOYEE_A) as session:
                await repository(session).append_user(chat.id, "rollback", uuid4())
                raise RuntimeError
        async with uow.authenticated(EMPLOYEE_A) as session:
            repo = repository(session)
            current = await repo.get(chat.id)
            assert current.title == "Renamed" and current.mode == "KNOWLEDGE"
            assert (await repo.list(limit=1)).items == (current,)
            page = await repo.history(chat.id, limit=2)
            assert [m.sequence_number for m in page.items] == [2, 3]
            assert page.next_cursor
            with pytest.raises(ValueError):
                await repo.history(chats[0].id, cursor=page.next_cursor)
            earlier = await repo.history(chat.id, cursor=page.next_cursor)
            assert [m.sequence_number for m in earlier.items] == [1]
            assert not earlier.next_cursor
        for owner in (ADMIN, EMPLOYEE_B, ADMIN_OTHER_TENANT, EMPLOYEE_A):
            async with uow.authenticated(owner) as session:
                repo = repository(session)
                if owner == EMPLOYEE_A:
                    assert await session.scalar(
                        text("SELECT agent.soft_delete_conversation(:id)"),
                        {"id": chat.id},
                    )
                assert chat.id not in {item.id for item in (await repo.list()).items}
                with pytest.raises(LookupError):
                    await repo.get(chat.id)
                with pytest.raises(LookupError):
                    await repo.rename(chat.id, "denied")
                with pytest.raises(LookupError):
                    await repo.history(chat.id)
                with pytest.raises(LookupError):
                    await repo.append_user(chat.id, "denied", uuid4())
        with pytest.raises(PermissionError):
            async with uow.authenticated(INACTIVE):
                pytest.fail("Inactive user admitted")


async def test_worker_finalization_and_source_loss(corpus, inspector):
    document, version, chunk = corpus
    edition = version(document(EMPLOYEE_B))
    key = chunk(edition)
    async with database() as uow:
        async with uow.authenticated(EMPLOYEE_A) as session:
            repo = repository(session)
            chat = await repo.create("KNOWLEDGE")
            prompt = await repo.append_user(chat.id, "Question", uuid4())
            execution = await session.scalar(
                text("""
                INSERT INTO agent.executions(tenant_id,user_id,conversation_id,input_message_id,llm_provider,llm_model,correlation_id)
                VALUES (:tenant,:owner,:chat,:prompt,'fake','fixture',:correlation) RETURNING id
            """),
                dict(
                    tenant=chat.tenant_id,
                    owner=chat.user_id,
                    chat=chat.id,
                    prompt=prompt.id,
                    correlation=uuid4(),
                ),
            )
            assert (await repo.get(chat.id)).active_execution_id == execution
        engine = create_database_engine(
            WorkerSettings(document_storage_root="/tmp/fixture")
        )
        try:
            async with UnitOfWork(create_session_factory(engine)).authenticated(
                EMPLOYEE_A
            ) as session:
                repo = repository(session)
                with pytest.raises(PermissionError):
                    await repo.append_assistant(
                        chat.id, "Invalid", execution, chunk_ids=(key, uuid4())
                    )
                answer = await repo.append_assistant(
                    chat.id,
                    "Answer [1]",
                    execution,
                    answer_status="ANSWERED",
                    chunk_ids=(key,),
                )
                assert answer.sequence_number == 2
                assert answer.citations == (
                    Citation(1, Source(edition[0], edition[2], key, (2,))),
                )
            async with uow.authenticated(EMPLOYEE_A) as session:
                repo = repository(session)
                assert (await repo.history(chat.id)).items == (prompt, answer)
                inspector.execute(
                    "UPDATE knowledge.documents SET active_version_id=NULL WHERE id=%s",
                    (edition[0],),
                )
                assert (await repo.history(chat.id)).items[-1].citations == (
                    Citation(1, None),
                )
                inspector.execute(
                    "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s",
                    (edition[0],),
                )
                assert not (await repo.history(chat.id)).items[-1].citations
                follow = await repo.append_user(chat.id, "What about it?", uuid4())
                for status in ("QUEUED", "FAILED", "CANCELLED", "COMPLETED"):
                    inspector.execute(
                        "UPDATE agent.executions SET status=%s WHERE id=%s",
                        (status, execution),
                    )
                    _, turns = await repo.question_context(chat.id, follow.id)
                    assert turns == (
                        HistoryTurn(
                            "Question",
                            answer.content if status == "COMPLETED" else None,
                        ),
                    )
        finally:
            await engine.dispose()
            inspector.execute(
                "DELETE FROM agent.message_citations WHERE message_id IN (SELECT id FROM agent.messages WHERE conversation_id=%s)",
                (chat.id,),
            )


async def test_context_scope_order_and_connection_release():
    async with database(pool_size=1) as uow:
        async with uow.authenticated(EMPLOYEE_A) as session:
            repo = repository(session)
            chat = await repo.create("KNOWLEDGE")
            other = await repo.create("KNOWLEDGE")
            await repo.append_user(other.id, "Other conversation", uuid4())
            for i in range(7):
                await repo.append_user(chat.id, f"Policy {i}", uuid4())
            current = await repo.append_user(chat.id, "Does it apply?", uuid4())
            await repo.append_user(chat.id, "Later", uuid4())
            assert await repo.question_context(chat.id, current.id) == (
                current.content,
                tuple(HistoryTurn(f"Policy {i}", None) for i in range(2, 7)),
            )
            with pytest.raises(LookupError):
                await repo.question_context(other.id, current.id)

        async def generate(request):
            async with uow.authenticated(EMPLOYEE_A) as session:
                assert await session.scalar(text("SELECT 1")) == 1
            return LLMResponse(text='{"topic":"Policy 6"}')

        provider = Mock(generate=AsyncMock(side_effect=generate))
        resolver = QueryResolver(
            provider, Mock(validate_tokens=AsyncMock()), PromptBuilder()
        )
        answer = Mock(execute=AsyncMock())
        case = ConversationalAnswer(uow, b"fixture", resolver, answer)
        for owner in (EMPLOYEE_B, ADMIN, ADMIN_OTHER_TENANT, INACTIVE):
            with pytest.raises(PermissionError if owner == INACTIVE else LookupError):
                await case.execute(owner, chat.id, current.id)
        provider.generate.assert_not_called()
        await asyncio.wait_for(case.execute(EMPLOYEE_A, chat.id, current.id), 3)
        call = answer.execute.await_args
        assert call.args[0].text == "Policy 6 Does it apply?"
        assert (
            call.args[1] == EMPLOYEE_A
            and call.kwargs["original_question"] == current.content
        )

        async def slow(request):
            await asyncio.sleep(10)

        provider.generate.side_effect = slow
        with pytest.raises(LLMTimeout):
            await case.execute(
                EMPLOYEE_A,
                chat.id,
                current.id,
                deadline=asyncio.get_running_loop().time() + 0.2,
            )
        answer.execute.assert_awaited_once()
        async with uow.authenticated(EMPLOYEE_A) as session:
            assert await session.scalar(
                text("SELECT agent.soft_delete_conversation(:id)"), {"id": chat.id}
            )
            with pytest.raises(LookupError):
                await repository(session).question_context(chat.id, current.id)
