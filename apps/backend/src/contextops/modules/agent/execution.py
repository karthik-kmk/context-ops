"""Fenced interactive jobs. Only short transitions hold database locks."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.modules.retrieval.answer import AnswerValidationFailed, KnowledgeAnswer
from contextops.modules.retrieval.domain import InvalidQuery
from contextops.modules.retrieval.hybrid import RetrievalUnavailable
from contextops.modules.retrieval.prompt import QuestionTooLong
from contextops.shared.database import AuthorizationContext, UnitOfWork
from contextops.shared.jobs.application import HEARTBEAT_SECONDS, retry_delay
from contextops.shared.llm.exceptions import LLMError, LLMTimeout

from .conversation import ConversationalAnswer
from .graph import Busy, PostgresAgentGraph
from .orchestration import AgentState, DocumentSource, MailSource
from .postgres import PostgresChatRepository


@dataclass(frozen=True, slots=True)
class Claim:
    owner: AuthorizationContext
    job: UUID
    chat: UUID
    execution: UUID
    message: UUID
    token: UUID
    attempt: int
    seconds: float
    agent: bool = False


class FenceLost(Exception):
    pass


async def event(
    session: AsyncSession,
    execution: UUID,
    kind: str,
    message: UUID | None = None,
    *,
    action: UUID | None = None,
    tool: str | None = None,
    call: UUID | None = None,
) -> None:
    await session.execute(
        text("""
        WITH next AS (
            UPDATE agent.executions SET next_event_sequence=next_event_sequence+1
            WHERE id=:id RETURNING tenant_id,user_id,id,next_event_sequence-1 AS seq,generation_attempt
        )
        INSERT INTO agent.execution_events(tenant_id,user_id,execution_id,sequence_number,event_type,payload)
        SELECT tenant_id,user_id,id,seq,:kind,jsonb_strip_nulls(jsonb_build_object(
            'generation_attempt',generation_attempt,'message_id',CAST(:message AS uuid),
            'action_id',CAST(:action AS uuid),'tool_name',CAST(:tool AS text),'tool_call_id',CAST(:call AS uuid))) FROM next
    """),
        dict(
            id=execution,
            kind=kind,
            message=message,
            action=action,
            tool=tool,
            call=call,
        ),
    )


@dataclass(frozen=True)
class InteractiveJob:
    uow: UnitOfWork
    claim: Claim

    def params(self) -> dict[str, UUID | int]:
        return dict(
            job=self.claim.job,
            token=self.claim.token,
            id=self.claim.execution,
            attempt=self.claim.attempt,
        )

    async def check(self) -> None:
        async with self.uow.authenticated(self.claim.owner) as db:
            await self._lock(db)

    async def _lock(self, db: AsyncSession) -> None:
        if not await db.scalar(
            text("""
            SELECT 1 FROM infra.jobs j JOIN agent.executions e ON e.id=j.resource_id
            WHERE j.id=:job AND j.claim_token=:token AND j.attempt_count=:attempt
            AND e.id=:id AND e.status='RUNNING' AND e.cancel_requested_at IS NULL
            AND j.job_type='AGENT_EXECUTION' AND j.status='RUNNING'
            AND j.lease_expires_at>clock_timestamp() FOR UPDATE OF e,j
        """),
            self.params(),
        ):
            raise FenceLost

    async def activity(self, kind: str, name: str, key: str) -> None:
        # Keep untrusted provider IDs out of durable events.
        call = uuid5(self.claim.execution, key)
        async with self.uow.authenticated(self.claim.owner) as db:
            await self._lock(db)
            await event(db, self.claim.execution, kind, tool=name, call=call)
            if name == "search_knowledge" and kind == "tool.completed":
                await event(db, self.claim.execution, "retrieval.completed")

    async def suspend(self, db: AsyncSession, action: UUID) -> None:
        """Commit the proposal, waiting events and release of this job together."""
        if not await db.scalar(
            text("""
            UPDATE infra.jobs SET status='SUCCEEDED',completed_at=clock_timestamp(),
                updated_at=clock_timestamp(),claim_token=NULL,lease_expires_at=NULL
            WHERE id=:job AND resource_id=:id AND claim_token=:token AND attempt_count=:attempt
              AND status='RUNNING' AND job_type='AGENT_EXECUTION' AND lease_expires_at>clock_timestamp()
            RETURNING id
        """),
            self.params(),
        ):
            raise FenceLost
        for kind in ("action.proposed", "execution.awaiting_approval"):
            await event(db, self.claim.execution, kind, action=action)


class KnowledgeWorker:
    def __init__(
        self,
        uow: UnitOfWork,
        answer: ConversationalAnswer,
        graph: PostgresAgentGraph | None = None,
    ):
        self.graph = graph
        self.uow = uow
        self.answer = answer

    @asynccontextmanager
    async def locked(
        self, owner: AuthorizationContext, job: UUID
    ) -> AsyncIterator[AsyncSession]:
        async with self.uow.authenticated(owner) as session:
            if not await session.scalar(
                text("SELECT identity.lock_active_dispatch_owner()")
            ):
                raise FenceLost
            chat = await session.scalar(
                text("""
                SELECT c.id FROM infra.jobs j JOIN agent.executions e ON e.id=j.resource_id
                JOIN agent.conversations c ON c.id=e.conversation_id
                WHERE j.id=:job AND j.queue_name='interactive' AND j.job_type=c.mode||'_EXECUTION'
                  AND j.deduplication_key=j.job_type||':'||e.id::text
                  AND (j.tenant_id,j.owner_user_id)=(e.tenant_id,e.user_id) AND c.deleted_at IS NULL
                FOR UPDATE OF c
            """),
                dict(job=job),
            )
            if chat is None:
                raise FenceLost
            yield session

    async def claim(self, job: UUID, *, recover: bool = False) -> Claim | None:
        async with self.uow.unscoped() as session:
            row = (
                await session.execute(
                    text("""
                SELECT tenant_id,owner_user_id FROM infra.lookup_job_owner(:job)
                WHERE job_type IN ('KNOWLEDGE_EXECUTION','AGENT_EXECUTION') AND queue_name='interactive'
            """),
                    dict(job=job),
                )
            ).one_or_none()
        if not row:
            return None
        owner = AuthorizationContext(*row)
        try:
            async with self.locked(owner, job) as session:
                state = (
                    await session.execute(
                        text("""
                    SELECT j.job_type,j.claim_token,j.attempt_count,j.max_attempts,e.id,e.conversation_id,
                        e.input_message_id,e.cancel_requested_at,
                        180-extract(epoch FROM clock_timestamp()-coalesce(e.started_at,clock_timestamp())) AS remaining
                    FROM infra.jobs j JOIN agent.executions e ON e.id=j.resource_id
                    JOIN agent.messages m ON m.id=e.input_message_id AND m.execution_id=e.id
                    WHERE j.id=:job AND m.role='USER' AND m.status='COMPLETED'
                      AND ((:recover AND j.status='RUNNING' AND j.lease_expires_at<=clock_timestamp()
                            AND e.status='RUNNING')
                        OR (NOT :recover AND j.status IN ('PENDING','QUEUED','RETRY_WAIT')
                            AND j.available_at<=clock_timestamp() AND j.attempt_count<j.max_attempts
                            AND e.status='QUEUED'))
                    FOR UPDATE OF e,j
                """),
                        dict(job=job, recover=recover),
                    )
                ).one_or_none()
                if state is None:
                    return None
                if recover:
                    expired = Claim(
                        owner,
                        job,
                        state.conversation_id,
                        state.id,
                        state.input_message_id,
                        state.claim_token,
                        state.attempt_count,
                        float(state.remaining),
                        state.job_type == "AGENT_EXECUTION",
                    )
                    await self._finish(
                        session, expired, None, "LEASE_EXPIRED", recover=True
                    )
                    return None
                token = await session.scalar(
                    text("""
                    UPDATE infra.jobs SET status='RUNNING',attempt_count=attempt_count+1,
                        claim_token=gen_random_uuid(),lease_expires_at=clock_timestamp()+interval '60 seconds',
                        last_heartbeat_at=clock_timestamp(),updated_at=clock_timestamp(),
                        started_at=coalesce(started_at,clock_timestamp()),last_error_code=NULL
                    WHERE id=:job RETURNING claim_token
                """),
                    dict(job=job),
                )
                assert token is not None
                await session.execute(
                    text("""
                    UPDATE agent.executions SET status='RUNNING',generation_attempt=generation_attempt+1,
                        started_at=coalesce(started_at,clock_timestamp()),updated_at=clock_timestamp()
                    WHERE id=:id
                """),
                    dict(id=state.id),
                )
                claim = Claim(
                    owner,
                    job,
                    state.conversation_id,
                    state.id,
                    state.input_message_id,
                    token,
                    state.attempt_count + 1,
                    min(180, float(state.remaining)),
                    state.job_type == "AGENT_EXECUTION",
                )
                if state.cancel_requested_at or claim.seconds <= 0:
                    await self._finish(session, claim, None, "EXECUTION_TIMEOUT")
                    return None
                await event(
                    session,
                    state.id,
                    "execution.resumed"
                    if claim.agent and claim.attempt > 1
                    else "execution.started",
                )
                return claim
        except (PermissionError, FenceLost):
            return None

    async def heartbeat(self, claim: Claim) -> bool:
        async with self.uow.authenticated(claim.owner) as session:
            return bool(
                await session.scalar(
                    text("""
                UPDATE infra.jobs j SET last_heartbeat_at=clock_timestamp(),
                    lease_expires_at=clock_timestamp()+interval '60 seconds',updated_at=clock_timestamp()
                FROM agent.executions e WHERE j.id=:job AND j.claim_token=:token
                  AND j.status='RUNNING' AND j.lease_expires_at>clock_timestamp()
                  AND e.id=j.resource_id AND e.status='RUNNING' AND e.cancel_requested_at IS NULL
                RETURNING j.id
            """),
                    dict(job=claim.job, token=claim.token),
                )
            )

    async def finish(
        self,
        claim: Claim,
        answer: KnowledgeAnswer | AgentState | None,
        error: str | None = None,
    ) -> None:
        try:
            async with self.locked(claim.owner, claim.job) as session:
                await self._finish(session, claim, answer, error)
        except (FenceLost, PermissionError):
            return

    async def _publish_agent(
        self, session: AsyncSession, claim: Claim, state: AgentState
    ) -> UUID:
        final = state.final
        if (
            not claim.agent
            or (state.execution, state.conversation) != (claim.execution, claim.chat)
            or not final
            or state.error
            or state.binding
        ):
            raise PermissionError
        evidence = {
            item.source for result in state.tool_results for item in result.items
        }
        if any(c not in evidence for c in final.citations):
            raise PermissionError
        if state.connection and not await session.scalar(
            text("""
            SELECT 1 FROM integrations.connections WHERE id=:id AND user_id=:owner AND tenant_id=:tenant
            AND connection_version=:v AND status='CONNECTED' AND provider='GMAIL' FOR SHARE
        """),
            dict(
                id=state.connection.id,
                owner=claim.owner.user_id,
                tenant=claim.owner.tenant_id,
                v=state.connection.version,
            ),
        ):
            raise PermissionError
        docs = [
            (i, c)
            for i, c in enumerate(final.citations, 1)
            if isinstance(c, DocumentSource)
        ]
        versions = {s.version_id for s in evidence if isinstance(s, DocumentSource)}
        if versions and not await session.scalar(
            text("SELECT agent.lock_answer_sources(CAST(:versions AS uuid[]))"),
            dict(versions=list(versions)),
        ):
            raise PermissionError
        repo = PostgresChatRepository(session, self.answer.cursor_key)
        message = await repo.append_assistant(
            claim.chat,
            final.answer,
            claim.execution,
            answer_status=final.answer_status,
            chunk_ids=tuple(c.chunk_id for _, c in docs),
            citation_numbers=tuple(i for i, _ in docs),
        )
        for stored, (number, doc) in zip(message.citations, docs, strict=True):
            source = stored.source
            if not source or (
                stored.citation_number,
                source.document_id,
                source.document_version_id,
                source.chunk_id,
            ) != (number, doc.document_id, doc.version_id, doc.chunk_id):
                raise PermissionError
        for number, citation in enumerate(final.citations, 1):
            if isinstance(citation, MailSource):
                if not state.connection:
                    raise PermissionError
                await session.execute(
                    text("""
                    INSERT INTO agent.mail_citations(tenant_id,user_id,message_id,citation_number,
                        connection_id,connection_version,gmail_message_id,gmail_thread_id)
                    VALUES(:t,:u,:message,:n,:connection,:v,:mail,:thread)
                """),
                    dict(
                        t=claim.owner.tenant_id,
                        u=claim.owner.user_id,
                        message=message.id,
                        n=number,
                        connection=state.connection.id,
                        v=state.connection.version,
                        mail=citation.message_id,
                        thread=citation.thread_id,
                    ),
                )
        await session.execute(
            text(
                "UPDATE agent.executions SET llm_call_count=:calls,tool_call_count=:reads WHERE id=:id"
            ),
            dict(calls=state.iterations, reads=state.reads, id=claim.execution),
        )
        return message.id

    async def _finish(
        self,
        session: AsyncSession,
        claim: Claim,
        answer: KnowledgeAnswer | AgentState | None,
        error: str | None,
        *,
        recover: bool = False,
    ) -> None:
        params = dict(
            job=claim.job,
            token=claim.token,
            id=claim.execution,
            attempt=claim.attempt,
            recover=recover,
        )
        row = (
            await session.execute(
                text("""
            SELECT e.cancel_requested_at,j.max_attempts,
                extract(epoch FROM clock_timestamp()-e.started_at) AS elapsed
            FROM agent.executions e JOIN infra.jobs j ON j.resource_id=e.id
            WHERE j.id=:job AND j.claim_token=:token AND j.attempt_count=:attempt
              AND e.id=:id AND e.status='RUNNING' AND j.status='RUNNING'
              AND (j.lease_expires_at<=clock_timestamp())=:recover
            FOR UPDATE OF j,e
        """),
                params,
            )
        ).one_or_none()
        if not row:
            raise FenceLost
        if row.cancel_requested_at:
            answer, error = None, "CANCELLED"
        elif row.elapsed >= 180:
            answer, error = None, "EXECUTION_TIMEOUT"
        message_id = None
        if isinstance(answer, AgentState):
            try:
                async with session.begin_nested():
                    message_id = await self._publish_agent(session, claim, answer)
            except PermissionError:
                error = "EVIDENCE_UNAVAILABLE"
        elif answer is not None:
            if claim.agent:
                raise FenceLost
            try:
                async with session.begin_nested():
                    versions = {c.document_version_id for c in answer.citations}
                    if versions and not await session.scalar(
                        text(
                            "SELECT agent.lock_answer_sources(CAST(:versions AS uuid[]))"
                        ),
                        {"versions": list(versions)},
                    ):
                        raise PermissionError
                    repo = PostgresChatRepository(session, self.answer.cursor_key)
                    message = await repo.append_assistant(
                        claim.chat,
                        answer.answer,
                        claim.execution,
                        answer_status=answer.answer_status,
                        chunk_ids=tuple(c.chunk_id for c in answer.citations),
                    )
                    for stored, source in zip(
                        message.citations, answer.citations, strict=True
                    ):
                        if (
                            stored.source is None
                            or stored.source.document_id != source.document_id
                            or stored.source.document_version_id
                            != source.document_version_id
                            or stored.source.page_references != source.page_references
                            or stored.citation_number != source.citation_number
                        ):
                            raise PermissionError
                    message_id = message.id
            except PermissionError:
                error = "EVIDENCE_UNAVAILABLE"
        retry = (
            error in ("LEASE_EXPIRED", "LLM_UNAVAILABLE", "RETRIEVAL_UNAVAILABLE")
            and claim.attempt < row.max_attempts
            and row.elapsed < 170
        )
        status = (
            "COMPLETED"
            if message_id
            else "CANCELLED"
            if error == "CANCELLED"
            else "QUEUED"
            if retry
            else "FAILED"
        )
        job_status = {"COMPLETED": "SUCCEEDED", "QUEUED": "RETRY_WAIT"}.get(
            status, status
        )
        available = await session.scalar(
            text("""
            UPDATE infra.jobs SET status=:status,claim_token=NULL,lease_expires_at=NULL,
                updated_at=clock_timestamp(),last_error_code=:error,
                available_at=clock_timestamp()+make_interval(secs=>:delay),
                completed_at=CASE WHEN NOT :retry THEN clock_timestamp() END
            WHERE id=:job AND claim_token=:token AND attempt_count=:attempt AND status='RUNNING'
              AND (lease_expires_at<=clock_timestamp())=:recover RETURNING available_at
        """),
            dict(
                **params,
                status=job_status,
                error=error,
                retry=retry,
                delay=retry_delay(claim.attempt) if retry else 0.0,
            ),
        )
        if available is None:
            raise FenceLost
        await session.execute(
            text("""
            UPDATE agent.executions SET status=:status,updated_at=clock_timestamp(),error_code=:error,
              active_processing_ms=(extract(epoch FROM clock_timestamp()-started_at)*1000)::bigint,
              completed_at=CASE WHEN NOT :retry THEN clock_timestamp() END
            WHERE id=:id
        """),
            dict(
                id=claim.execution,
                status=status,
                retry=retry,
                error=error if status == "FAILED" else None,
            ),
        )
        if retry:
            await session.execute(
                text("""
                INSERT INTO infra.outbox_events(tenant_id,job_id,job_attempt,event_type,aggregate_type,aggregate_id,payload,available_at)
                SELECT tenant_id,id,attempt_count,'job.requested','execution',resource_id,
                    jsonb_build_object('schema_version',1,'job_id',id),available_at FROM infra.jobs WHERE id=:job
            """),
                params,
            )
        if message_id:
            if not claim.agent:
                await event(session, claim.execution, "retrieval.completed")
            await event(session, claim.execution, "message.completed", message_id)
        await event(session, claim.execution, "execution." + status.lower(), message_id)
        if not retry:
            await session.execute(
                text("""
                INSERT INTO audit.events(tenant_id,actor_user_id,actor_type,event_type,resource_type,
                                         resource_id,outcome,metadata,correlation_id)
                SELECT tenant_id,user_id,'SYSTEM',:event,'execution',id,:outcome,'{}',correlation_id
                FROM agent.executions WHERE id=:id
            """),
                dict(
                    event="execution." + status.lower(),
                    outcome="FAILURE" if status == "FAILED" else "SUCCESS",
                    id=claim.execution,
                ),
            )

    async def _execute(
        self, claim: Claim, deadline: float
    ) -> KnowledgeAnswer | AgentState:
        if not claim.agent:
            return await self.answer.execute(
                claim.owner, claim.chat, claim.message, deadline=deadline
            )
        if not self.graph:
            raise RuntimeError("Agent checkpoint configuration missing")
        job = InteractiveJob(self.uow, claim)
        # A previous process may still be releasing its session lock. The outer
        # execution deadline and heartbeat bound this wait. No node ran on Busy.
        while True:
            try:
                return await self.graph.run(claim.owner, claim.execution, job=job)
            except Busy:
                await asyncio.sleep(1)

    async def run(self, job: UUID) -> None:
        claim = await self.claim(job)
        if not claim:
            return
        deadline = asyncio.get_running_loop().time() + claim.seconds
        task = asyncio.create_task(self._execute(claim, deadline))
        result = None
        error = None
        try:
            async with asyncio.timeout_at(deadline):
                while not (await asyncio.wait({task}, timeout=HEARTBEAT_SECONDS))[0]:
                    if not await self.heartbeat(claim):
                        return
                result = task.result()
                if isinstance(result, AgentState):
                    if result.waiting or result.dispatch:
                        return
                    if result.error or not result.final:
                        error = {
                            "deadline": "EXECUTION_TIMEOUT",
                            "cancelled": "CANCELLED",
                            "limit": "AGENT_LIMIT",
                        }.get(result.error or "", "AGENT_FAILED")
                        result = None
        except FenceLost:
            return
        except (LLMTimeout, TimeoutError):
            error = "LLM_TIMEOUT"
        except LLMError:
            error = "LLM_UNAVAILABLE"
        except RetrievalUnavailable:
            error = "RETRIEVAL_UNAVAILABLE"
        except (InvalidQuery, QuestionTooLong):
            error = "INVALID_QUERY"
        except AnswerValidationFailed:
            error = "ANSWER_VALIDATION_FAILED"
        except (LookupError, PermissionError):
            error = "ACCESS_REVOKED"
        except Exception:
            error = "EXECUTION_FAILED"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self.finish(claim, result, error)

    async def recover(self) -> None:
        after = None
        while True:
            async with self.uow.unscoped() as session:
                ids = (
                    await session.scalars(
                        text("SELECT * FROM infra.expired_interactive_jobs(:after)"),
                        {"after": after},
                    )
                ).all()
            for job in ids:
                await self.claim(job, recover=True)
            if len(ids) < 50:
                return
            after = ids[-1]
