from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Generic, Literal, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from redis.asyncio import Redis

from contextops.modules.identity.auth import (
    AuthContext,
    AuthError,
    session_digest,
    unauthenticated,
)
from contextops.modules.identity.auth_api import (
    SESSION_COOKIE,
    AuthRoute,
    correlation_id,
    require_auth,
    require_csrf_header,
)
from contextops.modules.identity.auth_security import ValkeyUserLimiter
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .domain import DEFAULT_TITLE, AnswerStatus, Message, Mode
from .postgres import PostgresChatRepository
from .submission import Receipt, SubmitMessage


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("content", "title", check_fields=False)
    @classmethod
    def valid_text(cls, value: str) -> str:
        if not value or not value.strip() or "\x00" in value:
            raise ValueError("Invalid text")
        return value


Title = Annotated[str, Field(min_length=1, max_length=200)]


class CreateConversation(Body):
    mode: Mode
    title: Title = DEFAULT_TITLE


class RenameConversation(Body):
    title: Title | None = None
    mode: Mode | None = None


class SubmitBody(Body):
    client_message_id: UUID
    content: str = Field(min_length=1, max_length=8000, repr=False)

    @field_validator("content", mode="before")
    @classmethod
    def check_length(cls, value: object) -> object:
        if isinstance(value, str) and len(value) > 8000:
            raise AuthError(422, "MESSAGE_TOO_LONG", "Message exceeds 8000 characters.")
        return value


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    mode: Mode
    active_execution_id: UUID | None
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime | None


class CitationResponse(BaseModel):
    citation_number: int
    unavailable: bool
    gmail_message_id: str | None = None
    gmail_thread_id: str | None = None
    document_id: UUID | None
    document_version_id: UUID | None
    chunk_id: UUID | None
    page_references: tuple[int, ...]


class MessageResponse(BaseModel):
    id: UUID
    sequence_number: int
    role: Literal["USER", "ASSISTANT"]
    content: str
    status: Literal["COMPLETED", "REDACTED"]
    answer_status: AnswerStatus | None
    execution_id: UUID | None
    citations: list[CitationResponse]
    created_at: datetime

    @classmethod
    def from_message(cls, m: Message) -> "MessageResponse":
        citations = []
        for citation in m.citations:
            source = citation.source
            citations.append(
                CitationResponse(
                    citation_number=citation.citation_number,
                    unavailable=source is None and not citation.gmail_message_id,
                    gmail_message_id=citation.gmail_message_id,
                    gmail_thread_id=citation.gmail_thread_id,
                    document_id=source.document_id if source else None,
                    document_version_id=source.document_version_id if source else None,
                    chunk_id=source.chunk_id if source else None,
                    page_references=source.page_references if source else (),
                )
            )
        return cls(
            id=m.id,
            sequence_number=m.sequence_number,
            role=m.role,
            content=m.content,
            status=m.status,
            answer_status=m.answer_status,
            execution_id=m.execution_id,
            citations=citations,
            created_at=m.created_at,
        )


T = TypeVar("T")


class Collection(BaseModel, Generic[T]):
    items: list[T]
    next_cursor: str | None
    has_more: bool


@dataclass(frozen=True, slots=True)
class ChatHttp:
    uow: UnitOfWork
    key: bytes
    general: ValkeyUserLimiter
    messages: ValkeyUserLimiter
    submission: SubmitMessage
    streams: Redis | None = None


@dataclass(frozen=True, slots=True)
class Caller:
    http: ChatHttp
    actor: AuthContext

    @asynccontextmanager
    async def repository(self) -> AsyncIterator[PostgresChatRepository]:
        scope = AuthorizationContext(self.actor.tenant_id, self.actor.user_id)
        async with chat_errors(), self.http.uow.authenticated(scope) as session:
            yield PostgresChatRepository(session, self.http.key)


async def caller(
    request: Request, actor: Annotated[AuthContext, Depends(require_auth)]
) -> Caller:
    http: ChatHttp | None = request.state.chat_http
    if http is None:
        raise AuthError(503, "CHAT_UNAVAILABLE", "Chat is unavailable.")
    await http.general.check(actor.tenant_id, actor.user_id)
    return Caller(http, actor)


@asynccontextmanager
async def chat_errors() -> AsyncIterator[None]:
    try:
        yield
    except LookupError:
        raise AuthError(
            404, "CONVERSATION_NOT_FOUND", "Conversation not found."
        ) from None
    except PermissionError:
        raise unauthenticated() from None


User = Annotated[Caller, Depends(caller)]
Limit = Annotated[int, Query(ge=1, le=100)]
BASE = "/api/v1/conversations"
router = APIRouter(prefix=BASE, tags=["conversations"], route_class=AuthRoute)
mutation = [Depends(require_csrf_header)]


@router.post("", status_code=201, dependencies=mutation)
async def create_conversation(
    body: CreateConversation, user: User, response: Response
) -> ConversationResponse:
    async with user.repository() as repo:
        chat = await repo.create(body.mode, body.title)
    response.headers["Location"] = f"{BASE}/{chat.id}"
    return ConversationResponse.model_validate(chat)


@router.get("")
async def list_conversations(
    user: User,
    q: str = "",
    mode: Mode | None = None,
    limit: Limit = 20,
    cursor: str | None = None,
) -> Collection[ConversationResponse]:
    async with user.repository() as repo:
        try:
            page = await repo.list(q=q, mode=mode, limit=limit, cursor=cursor)
        except ValueError:
            raise AuthError(
                400, "INVALID_CURSOR", "Invalid conversation cursor."
            ) from None
    return Collection[ConversationResponse](
        items=[ConversationResponse.model_validate(c) for c in page.items],
        next_cursor=page.next_cursor,
        has_more=page.next_cursor is not None,
    )


@router.get("/{id}")
async def get_conversation(id: UUID, user: User) -> ConversationResponse:
    async with user.repository() as repo:
        return ConversationResponse.model_validate(await repo.get(id))


@router.patch("/{id}", dependencies=mutation)
async def rename_conversation(
    id: UUID, body: RenameConversation, user: User
) -> ConversationResponse:
    async with user.repository() as repo:
        if "mode" in body.model_fields_set:
            await repo.get(id)
            raise AuthError(
                409, "CONVERSATION_MODE_IMMUTABLE", "Conversation mode cannot change."
            )
        if body.title is None:
            raise AuthError(422, "VALIDATION_ERROR", "A title is required.")
        return ConversationResponse.model_validate(await repo.rename(id, body.title))


@router.get("/{id}/messages")
async def history(
    id: UUID, user: User, limit: Limit = 50, cursor: str | None = None
) -> Collection[MessageResponse]:
    async with user.repository() as repo:
        try:
            page = await repo.history(id, limit=limit, cursor=cursor)
        except ValueError:
            raise AuthError(400, "INVALID_CURSOR", "Invalid history cursor.") from None
    return Collection[MessageResponse](
        items=[MessageResponse.from_message(m) for m in page.items],
        next_cursor=page.next_cursor,
        has_more=page.next_cursor is not None,
    )


@router.post("/{id}/messages", status_code=202, dependencies=mutation)
async def submit_message(
    id: UUID, body: SubmitBody, user: User, request: Request, response: Response
) -> Receipt:
    actor = user.actor
    await user.http.messages.check(actor.tenant_id, actor.user_id)
    digest = session_digest(request.cookies.get(SESSION_COOKIE))
    if digest is None:
        raise unauthenticated()
    async with chat_errors():
        receipt = await user.http.submission.submit(
            actor, digest, id, body.client_message_id, body.content, correlation_id()
        )
    response.headers["Location"] = f"/api/v1/executions/{receipt.execution_id}"
    return receipt
