import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database
from test_database import pytestmark as database_mark
from test_vector_retrieval_pg import ADMIN, INACTIVE
from test_vector_retrieval_pg import anyio_backend as anyio_backend
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.agent.domain import Citation, Source
from contextops.modules.agent.postgres import PostgresChatRepository
from contextops.shared.config import WorkerSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)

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
        finally:
            await engine.dispose()
            inspector.execute(
                "DELETE FROM agent.message_citations WHERE message_id IN (SELECT id FROM agent.messages WHERE conversation_id=%s)",
                (chat.id,),
            )
