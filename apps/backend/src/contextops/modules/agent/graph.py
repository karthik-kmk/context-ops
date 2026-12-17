"""Private LangGraph adapter. One session and advisory lock per active invocation."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TypedDict
from uuid import UUID

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from psycopg.rows import dict_row
from sqlalchemy import text

from contextops.modules.integrations.mail_access import execution_connection
from contextops.modules.retrieval.prompt import HistoryTurn
from contextops.shared.database import AuthorizationContext, UnitOfWork
from contextops.shared.llm.exceptions import LLMTimeout
from contextops.shared.llm.ports import LLMProviderPort

from .orchestration import (
    ACTIVE_SECONDS,
    LLM_SECONDS,
    MAX_ITERATIONS,
    MAX_PARALLEL,
    MAX_READS,
    AgentState,
    ReadCall,
    ReadResult,
)
from .postgres import PostgresChatRepository
from .reads import AgentReads, normalize
from .reasoning import BUILDER, bound_results, finish, request_for


class ExecutionCancelled(Exception):
    pass


class Busy(Exception):
    pass


class _Channels(TypedDict):
    state: str
    deadline: float


type Check = Callable[[AgentState], Awaitable[None]]


def _update(agent: AgentState, **changes: object) -> dict[str, str]:
    return {"state": agent.model_copy(update=changes).model_dump_json()}


def _prepare_context(state: _Channels) -> dict[str, str]:
    agent = AgentState.model_validate_json(state["state"])
    if agent.iterations >= MAX_ITERATIONS:
        return _update(agent, error="limit")
    if agent.llm_seconds >= LLM_SECONDS:
        return _update(agent, error="deadline")
    return _update(agent, iterations=agent.iterations + 1, started=time.time())


def _reserve_reads(state: _Channels) -> dict[str, str]:
    agent = AgentState.model_validate_json(state["state"])
    size = min(MAX_PARALLEL, len(agent.pending))
    if not agent.can_read(size):
        return _update(agent, error="limit")
    return _update(agent, reads=agent.reads + size)


def _route(data: _Channels) -> str:
    agent = AgentState.model_validate_json(data["state"])
    if agent.error or agent.final:
        return END
    if agent.pending:
        return "reserve_reads"
    return "prepare_context"


async def _invoke(
    initial: AgentState,
    provider: LLMProviderPort,
    saver: BaseCheckpointSaver[str],
    deadline: float,
    *,
    pause: bool = False,
    owner: AuthorizationContext | None = None,
    reads: AgentReads | None = None,
    check: Check | None = None,
) -> AgentState:
    async def verify(agent: AgentState) -> None:
        try:
            if check:
                await check(agent)
            if reads and owner:
                await reads.verify(owner, agent)
        except ExecutionCancelled:
            raise
        except Exception:
            # Never checkpoint exception strings from database or authorization adapters.
            raise PermissionError("Agent access could not be verified") from None

    async def reason(state: _Channels) -> dict[str, str]:
        agent = AgentState.model_validate_json(state["state"])
        await verify(agent)
        try:
            request = request_for(agent)
        except ValueError:
            return _update(agent, error="limit")
        start = time.monotonic()
        remaining = LLM_SECONDS - agent.llm_seconds
        try:
            async with asyncio.timeout(remaining):
                response = await provider.generate(request)
        except (TimeoutError, LLMTimeout):
            return _update(agent, error="deadline", llm_seconds=LLM_SECONDS)
        except Exception:
            used = min(LLM_SECONDS, agent.llm_seconds + time.monotonic() - start)
            return _update(
                agent, error="generation_failed", llm_seconds=used, started=None
            )
        elapsed = time.monotonic() - start
        if elapsed >= remaining:
            return _update(agent, error="deadline", llm_seconds=LLM_SECONDS)
        agent = agent.model_copy(
            update=dict(llm_seconds=agent.llm_seconds + elapsed, started=None)
        )
        await verify(agent)
        if response.tool_calls:
            if (
                agent.iterations >= MAX_ITERATIONS
                or agent.reads + len(response.tool_calls) > MAX_READS
            ):
                return _update(agent, error="limit")
            try:
                pending = normalize(response.tool_calls, agent)
            except ValueError:
                return _update(agent, error="unsupported")
            return _update(agent, pending=pending)
        try:
            return _update(agent, final=finish(response, agent))
        except ValueError:
            return _update(agent, error="generation_failed")

    async def read_tools(state: _Channels) -> dict[str, str]:
        agent = AgentState.model_validate_json(state["state"])
        if not reads or not owner:
            return _update(agent, error="unsupported")
        batch = agent.pending[:MAX_PARALLEL]

        async def one(call: ReadCall) -> ReadResult:
            await verify(agent)
            assert reads and owner
            result = await reads.read(owner, agent, call)
            await verify(agent)
            return result

        tasks = [asyncio.create_task(one(call)) for call in batch]
        try:
            results = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        updated = agent.model_copy(
            update=dict(
                pending=agent.pending[len(batch) :],
                tool_results=bound_results(agent, agent.tool_results + tuple(results)),
            )
        )
        await verify(updated)
        return _update(updated)

    builder = StateGraph(_Channels)
    builder.add_node("prepare_context", _prepare_context)
    builder.add_node("reason", reason)
    builder.add_node("reserve_reads", _reserve_reads)
    builder.add_node("read_tools", read_tools)
    builder.add_edge(START, "prepare_context")
    builder.add_conditional_edges(
        "prepare_context",
        lambda data: (
            END if AgentState.model_validate_json(data["state"]).error else "reason"
        ),
    )
    builder.add_conditional_edges(
        "reserve_reads",
        lambda data: (
            END if AgentState.model_validate_json(data["state"]).error else "read_tools"
        ),
    )
    builder.add_conditional_edges("reason", _route)
    builder.add_conditional_edges("read_tools", _route)
    graph = builder.compile(
        checkpointer=saver, interrupt_before=["reason"] if pause else None
    )
    config: RunnableConfig = {
        "configurable": {"thread_id": str(initial.execution)},
        "recursion_limit": 48,
    }
    try:
        async with asyncio.timeout(deadline - time.time()) as timer:
            snapshot = await graph.aget_state(config)
            payload: _Channels | None = {
                "state": initial.model_dump_json(),
                "deadline": deadline,
            }
            if snapshot.values:
                saved = AgentState.model_validate_json(snapshot.values["state"])
                if (saved.execution, saved.conversation, saved.question) != (
                    initial.execution,
                    initial.conversation,
                    initial.question,
                ):
                    raise PermissionError
                await verify(saved)
                if not snapshot.next:
                    return saved
                deadline = min(deadline, snapshot.values["deadline"])
                timer.reschedule(
                    asyncio.get_running_loop().time() + deadline - time.time()
                )
                payload = None
            if deadline <= time.time():
                raise TimeoutError
            # Charge interrupted attempts before replay. Completed batches are already
            # absent from pending, and a completed reason node is never replayed.
            if snapshot.next == ("reason",):
                spent = max(0, time.time() - saved.started) if saved.started else 0
                saved = saved.model_copy(
                    update=dict(llm_seconds=min(LLM_SECONDS, saved.llm_seconds + spent))
                )
                await graph.aupdate_state(
                    config,
                    _prepare_context(
                        {"state": saved.model_dump_json(), "deadline": deadline}
                    ),
                    as_node="prepare_context",
                )
            elif snapshot.next == ("read_tools",):
                await graph.aupdate_state(
                    config,
                    _reserve_reads(
                        {"state": saved.model_dump_json(), "deadline": deadline}
                    ),
                    as_node="reserve_reads",
                )
            result = await graph.ainvoke(payload, config, durability="sync")
            completed = AgentState.model_validate_json(result["state"])
            await verify(completed)
            return completed
    except TimeoutError:
        return initial.model_copy(update={"error": "deadline"})


class PostgresAgentGraph:
    def __init__(
        self,
        uow: UnitOfWork,
        provider: LLMProviderPort,
        dsn: str,
        reads: AgentReads,
    ):
        self._reads = reads
        self._uow = uow
        self._provider = provider
        self._dsn = dsn
        self._slots = asyncio.Semaphore(2)

    async def _load(
        self, owner: AuthorizationContext, execution: UUID, *, history: bool = False
    ) -> tuple[AgentState, float]:
        async with self._uow.authenticated(owner) as session:
            row = (
                await session.execute(
                    text("""
                SELECT e.conversation_id,e.input_message_id,m.content,e.active_processing_ms,e.cancel_requested_at
                FROM agent.executions e JOIN agent.conversations c ON c.id=e.conversation_id
                JOIN agent.messages m ON m.id=e.input_message_id AND m.execution_id=e.id
                WHERE e.id=:id AND e.tenant_id=:tenant AND e.user_id=:employee
                  AND e.status='RUNNING' AND c.deleted_at IS NULL AND c.mode='AGENT'
                  AND m.role='USER' AND m.status='COMPLETED'
            """),
                    dict(id=execution, tenant=owner.tenant_id, employee=owner.user_id),
                )
            ).one_or_none()
            turns: tuple[str, ...] = ()
            if history and row is not None:
                _, prior = await PostgresChatRepository.load_context(
                    session, row.conversation_id, row.input_message_id, "AGENT"
                )
                turns = tuple(
                    t.question
                    for t in BUILDER.bound_history(
                        tuple(HistoryTurn(t.question, None) for t in prior)
                    )
                    if t.question
                )
        if row is None:
            raise PermissionError
        state = AgentState(
            execution=execution,
            conversation=row.conversation_id,
            question=row.content,
            history=turns,
            error="cancelled" if row.cancel_requested_at else None,
        )
        return state, ACTIVE_SECONDS - max(0, row.active_processing_ms) / 1000

    async def run(self, owner: AuthorizationContext, execution: UUID) -> AgentState:
        state, remaining = await self._load(owner, execution)
        if state.error:
            return state
        if remaining <= 0:
            return state.model_copy(update={"error": "deadline"})
        deadline = time.time() + remaining
        try:
            async with asyncio.timeout(remaining), self._slots:
                async with await psycopg.AsyncConnection.connect(
                    self._dsn,
                    user="contextops_checkpointer",
                    autocommit=True,
                    row_factory=dict_row,
                    connect_timeout=5,
                    options="-c search_path=checkpoints,pg_catalog -c statement_timeout=5000",
                ) as conn:
                    cursor = await conn.execute(
                        "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS locked",
                        (str(execution),),
                    )
                    lock = await cursor.fetchone()
                    if not lock or not lock["locked"]:
                        raise Busy
                    state, _ = await self._load(owner, execution, history=True)
                    if state.error:
                        return state
                    await conn.execute(
                        "SELECT set_config('app.execution_id',%s,false)",
                        (str(execution),),
                    )
                    saver = AsyncPostgresSaver(
                        conn, serde=JsonPlusSerializer(allowed_msgpack_modules=[])
                    )
                    state = state.model_copy(
                        update=dict(
                            connection=await execution_connection(self._uow, owner)
                        )
                    )

                    async def check(agent: AgentState) -> None:
                        current, _ = await self._load(owner, execution)
                        if current.error:
                            raise ExecutionCancelled
                        if agent.connection != await execution_connection(
                            self._uow, owner
                        ):
                            raise PermissionError

                    task = asyncio.create_task(
                        _invoke(
                            state,
                            self._provider,
                            saver,
                            deadline,
                            owner=owner,
                            reads=self._reads,
                            check=check,
                        )
                    )
                    try:
                        while not (await asyncio.wait({task}, timeout=1))[0]:
                            current, _ = await self._load(owner, execution)
                            if current.error:
                                return current
                        result = await task
                        current, _ = await self._load(owner, execution)
                        return current if current.error else result
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
        except ExecutionCancelled:
            return state.model_copy(update={"error": "cancelled"})
        except TimeoutError:
            return state.model_copy(update={"error": "deadline"})
