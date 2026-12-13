"""Fenced knowledge jobs. Only short transitions hold database locks."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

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


class FenceLost(Exception):
    pass


async def event(
    session: AsyncSession, execution: UUID, kind: str, message: UUID | None = None
) -> None:
    await session.execute(
        text("""
        WITH next AS (
            UPDATE agent.executions SET next_event_sequence=next_event_sequence+1
            WHERE id=:id RETURNING tenant_id,user_id,id,next_event_sequence-1 AS seq,generation_attempt
        )
        INSERT INTO agent.execution_events(tenant_id,user_id,execution_id,sequence_number,event_type,payload)
        SELECT tenant_id,user_id,id,seq,:kind,jsonb_strip_nulls(jsonb_build_object(
            'generation_attempt',generation_attempt,'message_id',CAST(:message AS uuid))) FROM next
    """),
        dict(id=execution, kind=kind, message=message),
    )


class KnowledgeWorker:
    def __init__(self, uow: UnitOfWork, answer: ConversationalAnswer):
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
                WHERE j.id=:job AND j.job_type='KNOWLEDGE_EXECUTION'
                  AND j.deduplication_key='KNOWLEDGE_EXECUTION:'||e.id::text
                  AND c.mode='KNOWLEDGE' AND c.deleted_at IS NULL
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
                WHERE job_type='KNOWLEDGE_EXECUTION' AND queue_name='interactive'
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
                    SELECT j.claim_token,j.attempt_count,j.max_attempts,e.id,e.conversation_id,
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
                )
                if state.cancel_requested_at or claim.seconds <= 0:
                    await self._finish(session, claim, None, "EXECUTION_TIMEOUT")
                    return None
                await event(session, state.id, "execution.started")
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
        self, claim: Claim, answer: KnowledgeAnswer | None, error: str | None = None
    ) -> None:
        try:
            async with self.locked(claim.owner, claim.job) as session:
                await self._finish(session, claim, answer, error)
        except (FenceLost, PermissionError):
            return

    async def _finish(
        self,
        session: AsyncSession,
        claim: Claim,
        answer: KnowledgeAnswer | None,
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
        if answer is not None:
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

    async def run(self, job: UUID) -> None:
        claim = await self.claim(job)
        if not claim:
            return
        deadline = asyncio.get_running_loop().time() + claim.seconds
        task = asyncio.create_task(
            self.answer.execute(
                claim.owner, claim.chat, claim.message, deadline=deadline
            )
        )
        result = None
        error = None
        try:
            async with asyncio.timeout_at(deadline):
                while not (await asyncio.wait({task}, timeout=HEARTBEAT_SECONDS))[0]:
                    if not await self.heartbeat(claim):
                        return
                result = task.result()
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
                        text("SELECT * FROM infra.expired_knowledge_jobs(:after)"),
                        {"after": after},
                    )
                ).all()
            for job in ids:
                await self.claim(job, recover=True)
            if len(ids) < 50:
                return
            after = ids[-1]
