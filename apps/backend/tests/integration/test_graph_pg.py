import asyncio
import os
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import psycopg
import pytest
from langgraph.checkpoint.postgres.base import MIGRATIONS
from psycopg.conninfo import make_conninfo
from sqlalchemy import text
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database

from contextops.modules.actions.postgres import PostgresProposals
from contextops.modules.actions.proposals import Intent
from contextops.modules.agent.graph import Busy, PostgresAgentGraph
from contextops.modules.agent.reads import AgentReads
from contextops.modules.integrations.mail_access import execution_connection
from contextops.shared.config import WorkerSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.llm.fake import FakeProvider
from contextops.shared.llm.schemas import LLMRequest, LLMResponse, ToolCall

pytestmark = pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_CHECKPOINTER_PASSWORD")
    or os.getenv("CONTEXTOPS_DATABASE_INTEGRATION") != "1",
    reason="requires disposable graph harness",
)


abstention = '{"answer_status":"INSUFFICIENT_EVIDENCE","answer":"Insufficient evidence.","citations":[]}'


def test_restricted_resume() -> None:
    asyncio.run(verify())


async def seed(uow: UnitOfWork) -> UUID:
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
    return execution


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
        execution = await seed(uow)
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


@pytest.mark.parametrize("decision", ["APPROVED", "REJECTED", "EXPIRED", "CANCELLED"])
def test_proposals(decision: str) -> None:
    asyncio.run(proposal(decision))


async def proposal(decision: str) -> None:
    engine = create_database_engine(
        WorkerSettings(document_storage_root="/tmp/fixture")
    )
    worker = UnitOfWork(create_session_factory(engine))
    try:
        async with database() as app:
            execution = await seed(app)
            connection = await execution_connection(worker, EMPLOYEE_A)
            assert connection
            store = PostgresProposals(worker)
            call = ToolCall(
                name="propose_send_email",
                arguments={
                    "to": ["team@example.invalid"],
                    "subject": "Review",
                    "body": "private fixture",
                },
            )
            intent = Intent.parse(call)
            dsn = make_conninfo(
                host="postgres",
                dbname="contextops",
                user="contextops_checkpointer",
                password=os.environ["CONTEXTOPS_CHECKPOINTER_PASSWORD"],
            )
            provider = FakeProvider(LLMResponse(text="", tool_calls=(call,)))
            graph = PostgresAgentGraph(
                worker, provider, dsn, AgentReads(AsyncMock(), AsyncMock(), Mock())
            )
            paused = await graph.run(EMPLOYEE_A, execution)
            assert paused.waiting and paused.binding and not paused.dispatch
            binding = paused.binding
            assert (await graph.run(EMPLOYEE_A, execution)).binding == binding
            assert (
                await store.propose(EMPLOYEE_A, execution, connection, intent, 0)
                == binding
            )
            with pytest.raises(PermissionError):
                await store.propose(
                    EMPLOYEE_A,
                    execution,
                    connection,
                    Intent.parse(ToolCall(name="propose_email_draft", arguments={})),
                    0,
                )
            for other in (EMPLOYEE_B, ADMIN_OTHER_TENANT):
                with pytest.raises(PermissionError):
                    await store.decision(other, execution, connection, binding)
            with pytest.raises(PermissionError):
                await store.decision(
                    EMPLOYEE_A,
                    execution,
                    connection,
                    binding.model_copy(update={"payload_hash": "00" * 32}),
                )
            async with app.authenticated(EMPLOYEE_A) as db:
                params = dict(a=binding.action_id, e=execution, status=decision)
                assert (
                    await db.scalar(
                        text("""SELECT count(*) FROM actions.action_versions v JOIN actions.actions a ON a.id=v.action_id
                    WHERE a.execution_id=:e AND v.payload->>'body'='private fixture' AND a.expires_at-a.created_at=interval '24 hours'"""),
                        params,
                    )
                    == 1
                )
                if decision == "CANCELLED":
                    await db.execute(
                        text(
                            "UPDATE agent.executions SET cancel_requested_at=now() WHERE id=:e"
                        ),
                        params,
                    )
                else:
                    await db.execute(
                        text("UPDATE actions.actions SET status=:status WHERE id=:a"),
                        params,
                    )
                    await db.execute(
                        text("""INSERT INTO actions.action_approvals(tenant_id,user_id,action_id,action_version_id,
                        approved_by_user_id,decision,payload_hash,decided_at,valid_until)
                        SELECT a.tenant_id,a.user_id,a.id,v.id,a.user_id,:status,v.payload_hash,
                        CASE WHEN :expired THEN now()-interval '2 hours' ELSE now() END,
                        CASE WHEN :expired THEN now()-interval '1 hour' ELSE a.expires_at END
                        FROM actions.actions a JOIN actions.action_versions v ON v.id=a.current_version_id WHERE a.id=:a"""),
                        dict(
                            a=binding.action_id,
                            status="APPROVED" if decision == "EXPIRED" else decision,
                            expired=decision == "EXPIRED",
                        ),
                    )
            if decision == "EXPIRED":
                with pytest.raises(PermissionError):
                    await graph.run(EMPLOYEE_A, execution)
                return
            result = await graph.run(EMPLOYEE_A, execution)
            if decision == "CANCELLED":
                assert result.error == "cancelled" and not result.dispatch
            elif decision == "APPROVED":
                assert (
                    result.dispatch
                    and result.dispatch.version_id == binding.version_id
                    and result.dispatch.payload_hash == binding.payload_hash
                )
                assert result.outcome is None and not result.final
                assert (
                    await graph.run(EMPLOYEE_A, execution)
                ).dispatch == result.dispatch
            else:
                assert result.approval == "rejected" and not result.dispatch
            async with app.authenticated(EMPLOYEE_A) as db:
                assert not await db.scalar(
                    text("SELECT 1 FROM actions.action_attempts WHERE action_id=:a"),
                    params,
                )
    finally:
        await engine.dispose()
