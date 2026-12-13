from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.modules.identity.auth import AuthContext, AuthError, unauthenticated
from contextops.modules.identity.postgres import PostgresPreAuthLookup
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .postgres import PostgresChatRepository

ExecutionStatus = Literal[
    "QUEUED",
    "RUNNING",
    "AWAITING_APPROVAL",
    "AWAITING_ACTION",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]


@dataclass(frozen=True, slots=True)
class Receipt:
    conversation_id: UUID
    message_id: UUID
    execution_id: UUID
    status: ExecutionStatus


async def _enqueue(
    session: AsyncSession, execution: UUID, correlation: UUID, actor: AuthContext
) -> None:
    params = dict(
        job=uuid4(),
        tenant=actor.tenant_id,
        owner=actor.user_id,
        execution=execution,
        correlation=correlation,
        dedup=f"KNOWLEDGE_EXECUTION:{execution}",
    )
    await session.execute(
        text("""
        INSERT INTO infra.jobs
            (id,tenant_id,owner_user_id,job_type,resource_id,queue_name,
             deduplication_key,max_attempts,available_at,correlation_id)
        VALUES (:job,:tenant,:owner,'KNOWLEDGE_EXECUTION',:execution,'interactive',
                :dedup,2,now(),:correlation)
    """),
        params,
    )
    await session.execute(
        text("""
        INSERT INTO infra.outbox_events
            (tenant_id,job_id,event_type,aggregate_type,aggregate_id,payload,available_at)
        VALUES (:tenant,:job,'job.requested','execution',:execution,
                jsonb_build_object('schema_version',1,'job_id',CAST(:job AS uuid)),now())
    """),
        params,
    )


@dataclass(frozen=True, slots=True)
class SubmitMessage:
    uow: UnitOfWork
    key: bytes
    provider: str
    model: str

    async def submit(
        self,
        actor: AuthContext,
        digest: bytes,
        conversation: UUID,
        client_id: UUID,
        content: str,
        correlation: UUID,
    ) -> Receipt:
        scope = AuthorizationContext(actor.tenant_id, actor.user_id)
        async with self.uow.authenticated(scope) as session:
            # Read replay and active state in fresh statements after a competing commit.
            locked = await session.scalar(
                text("""
                SELECT id FROM agent.conversations WHERE id=:id AND deleted_at IS NULL
                FOR UPDATE
            """),
                {"id": conversation},
            )
            if locked is None:
                raise LookupError("Conversation not found")
            current = await PostgresPreAuthLookup(session).resolve_session(digest)
            if current is None or (
                current.tenant_id,
                current.user_id,
                current.session_id,
            ) != (actor.tenant_id, actor.user_id, actor.session_id):
                raise unauthenticated()
            AuthContext(
                current.tenant_id,
                current.user_id,
                current.role,
                current.session_id,
                current.must_change_password,
            ).require_password_changed()
            repo = PostgresChatRepository(session, self.key)
            chat = await repo.get(conversation)
            if chat.mode != "KNOWLEDGE":
                raise AuthError(
                    409, "AGENT_UNAVAILABLE", "Agent execution is not available."
                )
            existing = (
                await session.execute(
                    text("""
                SELECT m.id,m.content,e.id AS execution_id,e.status
                FROM agent.messages m LEFT JOIN agent.executions e ON e.input_message_id=m.id
                WHERE m.conversation_id=:id AND m.client_message_id=:client
            """),
                    dict(id=conversation, client=client_id),
                )
            ).one_or_none()
            if existing:
                if existing.content != content or existing.execution_id is None:
                    raise AuthError(
                        409, "IDEMPOTENCY_CONFLICT", "Message ID already used."
                    )
                return Receipt(
                    conversation, existing.id, existing.execution_id, existing.status
                )
            if chat.active_execution_id:
                raise AuthError(
                    409, "EXECUTION_ALREADY_ACTIVE", "An execution is already active."
                )
            message = await repo.append_user(conversation, content, client_id)
            execution = uuid4()
            await session.execute(
                text("""
                INSERT INTO agent.executions
                    (id,tenant_id,user_id,conversation_id,input_message_id,llm_provider,llm_model,correlation_id,next_event_sequence)
                VALUES (:execution,:tenant,:owner,:chat,:message,:provider,:model,:correlation,2)
            """),
                dict(
                    execution=execution,
                    tenant=actor.tenant_id,
                    owner=actor.user_id,
                    chat=conversation,
                    message=message.id,
                    provider=self.provider,
                    model=self.model,
                    correlation=correlation,
                ),
            )
            await session.execute(
                text("""
                UPDATE agent.messages SET execution_id=:execution WHERE id=:message
            """),
                dict(execution=execution, message=message.id),
            )
            await session.execute(
                text("""
                INSERT INTO agent.execution_events(tenant_id,user_id,execution_id,sequence_number,event_type,payload)
                VALUES (:tenant,:owner,:execution,1,'execution.queued','{"generation_attempt": 0}'::jsonb)
            """),
                dict(tenant=actor.tenant_id, owner=actor.user_id, execution=execution),
            )
            await _enqueue(session, execution, correlation, actor)
            return Receipt(conversation, message.id, execution, "QUEUED")
