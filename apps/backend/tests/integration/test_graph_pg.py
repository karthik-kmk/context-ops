import asyncio
import os
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import psycopg
import pytest
from langgraph.checkpoint.postgres.base import MIGRATIONS
from psycopg.conninfo import make_conninfo
from sqlalchemy import text
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database

from contextops.modules.agent.graph import Busy, PostgresAgentGraph
from contextops.modules.agent.reads import AgentReads
from contextops.shared.llm.fake import FakeProvider
from contextops.shared.llm.schemas import LLMRequest, LLMResponse

pytestmark = pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_CHECKPOINTER_PASSWORD")
    or os.getenv("CONTEXTOPS_DATABASE_INTEGRATION") != "1",
    reason="requires disposable graph harness",
)


abstention = '{"answer_status":"INSUFFICIENT_EVIDENCE","answer":"Insufficient evidence.","citations":[]}'


def test_restricted_resume() -> None:
    asyncio.run(verify())


async def verify() -> None:
    dsn = make_conninfo(
        host="postgres",
        dbname="contextops",
        user="contextops_checkpointer",
        password=os.environ["CONTEXTOPS_CHECKPOINTER_PASSWORD"],
    )
    entered, release = asyncio.Event(), asyncio.Event()

    class Blocking(FakeProvider):
        async def generate(self, request: LLMRequest) -> LLMResponse:
            entered.set()
            await release.wait()
            return self.response

    async with database() as uow:
        execution = uuid4()
        params = dict(
            t=EMPLOYEE_A.tenant_id,
            u=EMPLOYEE_A.user_id,
            c=uuid4(),
            m=uuid4(),
            e=execution,
        )
        async with uow.authenticated(EMPLOYEE_A) as session:
            for sql in [
                "INSERT INTO agent.conversations(id,tenant_id,user_id,title,mode) VALUES (:c,:t,:u,'Test','AGENT')",
                "INSERT INTO agent.messages(id,tenant_id,user_id,conversation_id,sequence_number,role,content,status) VALUES (:m,:t,:u,:c,1,'USER','question','COMPLETED')",
                "INSERT INTO agent.executions(id,tenant_id,user_id,conversation_id,input_message_id,llm_provider,llm_model,correlation_id,status) VALUES (:e,:t,:u,:c,:m,'fake','fake',:e,'RUNNING')",
                "UPDATE agent.messages SET execution_id=:e WHERE id=:m",
            ]:
                await session.execute(text(sql), params)
        reads = AgentReads(AsyncMock(), AsyncMock(), Mock())
        graph = PostgresAgentGraph(
            uow, Blocking(LLMResponse(text="unused")), dsn, reads
        )
        task = asyncio.create_task(graph.run(EMPLOYEE_A, execution))
        try:
            await asyncio.wait(
                {task, asyncio.create_task(entered.wait())},
                timeout=10,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task.done():
                await task
            assert entered.is_set()
            with pytest.raises(Busy):
                await graph.run(EMPLOYEE_A, execution)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        graph = PostgresAgentGraph(
            uow, FakeProvider(LLMResponse(text=abstention)), dsn, reads
        )
        for owner in (EMPLOYEE_B, ADMIN_OTHER_TENANT):
            with pytest.raises(PermissionError):
                await graph.run(owner, execution)
        result = await graph.run(EMPLOYEE_A, execution)
        assert (
            result.final
            and result.final.answer == "Insufficient evidence."
            and result.iterations == 2
        )
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as db:
            assert await (
                await db.execute(
                    "SELECT v FROM checkpoints.checkpoint_migrations ORDER BY v"
                )
            ).fetchall() == [(i,) for i in range(len(MIGRATIONS))]
            for thread in (None, str(uuid4()), str(execution)):
                if thread:
                    await db.execute(
                        "SELECT set_config('app.execution_id',%s,false)", (thread,)
                    )
                rows = await (
                    await db.execute(
                        "SELECT DISTINCT thread_id FROM checkpoints.checkpoints"
                    )
                ).fetchall()
                assert rows == ([(str(execution),)] if thread == str(execution) else [])
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await db.execute("SELECT id FROM agent.executions")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await db.execute(
                    "INSERT INTO checkpoints.checkpoints(thread_id,checkpoint_id,checkpoint) VALUES ('other','1','{}')"
                )
