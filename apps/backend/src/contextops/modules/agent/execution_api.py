"""Owner-scoped lifecycle and durable SSE. No provisional model output."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

from anyio import CancelScope
from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Receive, Scope, Send

from contextops.modules.identity.auth import AuthError, session_digest, unauthenticated
from contextops.modules.identity.auth_api import (
    SESSION_COOKIE,
    AuthRoute,
    correlation_id,
)
from contextops.modules.identity.postgres import PostgresPreAuthLookup
from contextops.shared.database import AuthorizationContext

from .api import User, mutation
from .cursor import Cursor
from .submission import ExecutionStatus

router = APIRouter(prefix="/api/v1", tags=["executions"], route_class=AuthRoute)
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}
HEARTBEAT = 15.0
POLL = 1.0


class ExecutionResponse(BaseModel):
    id: UUID
    conversation_id: UUID
    input_message_id: UUID
    assistant_message_id: UUID | None
    status: ExecutionStatus
    pending_action_id: UUID | None
    generation_attempt: int
    error_code: str | None
    cancel_requested: bool
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


@asynccontextmanager
async def authorized(user: User, request: Request) -> AsyncIterator[AsyncSession]:
    actor = user.actor
    digest = session_digest(request.cookies.get(SESSION_COOKIE))
    if digest is None:
        raise unauthenticated()
    try:
        async with user.http.uow.authenticated(
            AuthorizationContext(actor.tenant_id, actor.user_id)
        ) as session:
            current = await PostgresPreAuthLookup(session).resolve_session(digest)
            if (
                current is None
                or current.must_change_password
                or (current.tenant_id, current.user_id, current.session_id)
                != (actor.tenant_id, actor.user_id, actor.session_id)
            ):
                raise unauthenticated()
            yield session
    except PermissionError:
        raise unauthenticated() from None


async def detail(
    session: AsyncSession, id: UUID, *, lock: bool = False
) -> ExecutionResponse:
    if lock:
        await session.execute(
            text("""
            SELECT c.id FROM agent.conversations c JOIN agent.executions e ON e.conversation_id=c.id
            WHERE e.id=:id FOR UPDATE OF c
        """),
            dict(id=id),
        )
    row = (
        (
            await session.execute(
                text("""
        SELECT e.id,e.conversation_id,e.input_message_id,m.id AS assistant_message_id,e.status,
            a.id AS pending_action_id,e.generation_attempt,e.error_code,
            e.cancel_requested_at IS NOT NULL AS cancel_requested,e.created_at,e.started_at,e.completed_at
        FROM agent.executions e
        LEFT JOIN agent.messages m ON m.execution_id=e.id AND m.role='ASSISTANT' AND e.status='COMPLETED'
        LEFT JOIN actions.actions a ON a.execution_id=e.id AND a.status IN ('PROPOSED','AWAITING_APPROVAL','APPROVED','EXECUTING')
        WHERE e.id=:id
    """),
                dict(id=id),
            )
        )
        .mappings()
        .one_or_none()
    )
    if not row:
        raise AuthError(404, "EXECUTION_NOT_FOUND", "Execution not found.")
    return ExecutionResponse.model_validate(row)


async def audit(session: AsyncSession, resource: UUID, kind: str) -> None:
    await session.execute(
        text("""
        INSERT INTO audit.events(tenant_id,actor_user_id,actor_type,event_type,resource_type,resource_id,outcome,metadata,correlation_id)
        VALUES(identity.current_tenant_id(),identity.current_user_id(),'USER',:event,:kind,:resource,'SUCCESS','{}',:correlation)
    """),
        dict(
            event=kind,
            kind=kind.split(".")[0],
            resource=resource,
            correlation=correlation_id(),
        ),
    )


@router.get("/executions/{id}")
async def execution(id: UUID, user: User, request: Request) -> ExecutionResponse:
    async with authorized(user, request) as session:
        return await detail(session, id)


@router.post(
    "/executions/{id}/cancel",
    dependencies=mutation,
    responses={202: {"model": ExecutionResponse}},
)
async def cancel(
    id: UUID, user: User, request: Request, response: Response
) -> ExecutionResponse:
    async with authorized(user, request) as session:
        state = await detail(session, id, lock=True)
        if state.status in TERMINAL:
            return state
        await session.execute(
            text("SELECT agent.cancel_owned_work(:chat,:execution)"),
            dict(chat=state.conversation_id, execution=id),
        )
        state = await detail(session, id)
        if state.status == "CANCELLED":
            await audit(session, id, "execution.cancelled")
            response.status_code = 202
        return state


@router.delete("/conversations/{id}", dependencies=mutation, status_code=204)
async def delete_conversation(id: UUID, user: User, request: Request) -> Response:
    async with authorized(user, request) as session:
        if not await session.scalar(
            text("SELECT agent.soft_delete_conversation(:id)"), dict(id=id)
        ):
            raise AuthError(404, "CONVERSATION_NOT_FOUND", "Conversation not found.")
        await audit(session, id, "conversation.deleted")
    return Response(status_code=204)


# Atomic per-user slots across API processes. A crashed process loses its lease.
_SLOT = """
local now = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',now)
if not redis.call('ZSCORE',KEYS[1],ARGV[1]) and redis.call('ZCARD',KEYS[1]) >= 3 then return 0 end
redis.call('ZADD',KEYS[1],now+45,ARGV[1])
redis.call('EXPIRE',KEYS[1],50)
return 1
"""


class Stream:
    def __init__(self, id: UUID, user: User, request: Request):
        self.id = id
        self.user = user
        self.request = request
        self.codec = Cursor(
            user.http.key, user.actor.tenant_id, user.actor.user_id, "events", str(id)
        )
        self.key = f"contextops:streams:{user.actor.tenant_id}:{user.actor.user_id}"
        self.slot = str(uuid4())
        self.sequence = 0
        self.attempt = 0

    def resume(self, token: str) -> None:
        try:
            sequence, position, attempt = self.codec.decode(token).split("|")
            self.sequence = int(sequence)
            self.attempt = int(attempt)
            if (
                position != "0"
                or not 0 < self.sequence < 2**63
                or not 0 <= self.attempt < 2**31
            ):
                raise ValueError
        except ValueError:
            raise AuthError(
                400, "INVALID_EVENT_CURSOR", "Invalid event cursor."
            ) from None

    async def refresh(self) -> None:
        redis = self.user.http.streams
        try:
            if redis is not None:
                if not await redis.eval(_SLOT, 1, self.key, self.slot):
                    raise AuthError(
                        429, "STREAM_LIMIT_EXCEEDED", "Too many open streams."
                    )
                return
        except RedisError:
            pass
        raise AuthError(503, "STREAM_UNAVAILABLE", "Stream temporarily unavailable.")

    async def release(self) -> None:
        redis = self.user.http.streams
        if redis is not None:
            with CancelScope(shield=True):
                try:
                    await redis.zrem(self.key, self.slot)
                except RedisError:
                    pass

    async def read(self) -> tuple[list[str], bool]:
        async with authorized(self.user, self.request) as session:
            state = await detail(session, self.id)
            if (
                state.completed_at
                and (datetime.now(state.completed_at.tzinfo) - state.completed_at).days
                >= 7
            ):
                return [self.resync()], True
            if self.sequence and not await session.scalar(
                text("""
                SELECT 1 FROM agent.execution_events WHERE execution_id=:id AND sequence_number=:seq
                AND (payload->>'generation_attempt')::integer=:attempt
            """),
                dict(id=self.id, seq=self.sequence, attempt=self.attempt),
            ):
                return [self.resync()], True
            rows = (
                await session.execute(
                    text("""
                SELECT sequence_number,event_type,payload->>'generation_attempt' AS attempt,
                       payload->>'message_id' AS message,payload->>'action_id' AS action,
                       payload->>'tool_name' AS tool,payload->>'tool_call_id' AS call_id
                FROM agent.execution_events WHERE execution_id=:id AND sequence_number>:seq
                ORDER BY sequence_number LIMIT 50
            """),
                    dict(id=self.id, seq=self.sequence),
                )
            ).all()
        batch = []
        for row in rows:
            if row.sequence_number != self.sequence + 1 or row.event_type not in {
                "execution.queued",
                "execution.started",
                "retrieval.completed",
                "execution.resumed",
                "action.proposed",
                "action.completed",
                "execution.awaiting_approval",
                "execution.awaiting_action",
                "tool.started",
                "tool.completed",
                "tool.failed",
                "message.completed",
                "execution.completed",
                "execution.failed",
                "execution.cancelled",
            }:
                return [self.resync()], True
            self.sequence = row.sequence_number
            self.attempt = int(row.attempt or 0)
            cursor = self.codec.encode(f"{self.sequence}|0|{self.attempt}")
            data: dict[str, object] = dict(
                execution_id=str(self.id),
                sequence_number=self.sequence,
                generation_attempt=self.attempt,
            )
            if row.action:
                data["action_id"] = str(UUID(row.action))
            if row.tool:
                data.update(tool_name=row.tool, tool_call_id=row.call_id)
            if row.message:
                data["message_id"] = str(UUID(row.message))
                data["history_url"] = (
                    f"/api/v1/conversations/{state.conversation_id}/messages"
                )
            if row.event_type == "execution.failed":
                data["error_code"] = state.error_code
            batch.append(
                f"id: {cursor}\nevent: {row.event_type}\ndata: {json.dumps(data)}\n\n"
            )
        if state.status == "AWAITING_APPROVAL" and len(rows) < 50:
            return batch, True
        done = state.status in TERMINAL and len(rows) < 50
        if done and rows and rows[-1].event_type != "execution." + state.status.lower():
            return [self.resync()], True
        if done and not rows and not self.sequence:
            return [self.resync()], True
        return batch, done

    def resync(self) -> str:
        return f"event: stream.resync_required\ndata: {json.dumps({'execution_id': str(self.id)})}\n\n"

    async def iterate(self, initial: tuple[list[str], bool]) -> AsyncIterator[str]:
        batch, done = initial
        loop = asyncio.get_running_loop()
        heartbeat = loop.time() + HEARTBEAT
        try:
            while True:
                for frame in batch:
                    yield frame
                if done:
                    return
                if loop.time() >= heartbeat:
                    await self.refresh()
                    yield ": heartbeat\n\n"
                    heartbeat = loop.time() + HEARTBEAT
                if len(batch) < 50:
                    await asyncio.sleep(POLL)
                batch, done = await self.read()
        except AuthError:
            return


class EventResponse(StreamingResponse):
    """Release the Valkey slot even if the first ASGI send fails."""

    def __init__(self, stream: Stream, initial: tuple[list[str], bool]):
        self.stream = stream
        super().__init__(
            stream.iterate(initial),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.stream.release()


@router.get(
    "/executions/{id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def events(
    id: UUID,
    user: User,
    request: Request,
    last: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    stream = Stream(id, user, request)
    if last is not None:
        stream.resume(last)
    initial = await stream.read()
    await stream.refresh()
    return EventResponse(stream, initial)
