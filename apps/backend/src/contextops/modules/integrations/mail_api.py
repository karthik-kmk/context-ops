from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.security import APIKeyCookie
from pydantic import BaseModel, ConfigDict, Field

from contextops.modules.identity.auth import (
    AuthContext,
    AuthError,
    session_digest,
    unauthenticated,
)
from contextops.modules.identity.auth_api import (
    SESSION_COOKIE,
    AuthRoute,
    Problem,
    require_auth,
)
from contextops.shared.database import AuthorizationContext

from .api import Service
from .mail import EmailMessage, EmailThread, MailGatewayPort, Summary
from .mail_access import MailCursor, current_connection
from .tokens import reconnect


class ThreadParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=50, ge=1, le=50)
    cursor: str | None = Field(default=None, repr=False)


class ListParams(ThreadParams):
    folder: Literal["INBOX", "SENT", "UNREAD", "ALL"] = "INBOX"
    q: str = Field(
        default="", max_length=4096, pattern=r"^[^\x00-\x1f\x7f]*$", repr=False
    )
    limit: int = Field(default=20, ge=1, le=50)


class MessageList(BaseModel):
    items: tuple[Summary, ...]
    next_cursor: str | None
    has_more: bool


@dataclass(frozen=True, slots=True)
class Mailbox:
    gateway: MailGatewayPort
    owner: AuthorizationContext
    cursor: MailCursor


async def mailbox(
    request: Request,
    actor: Annotated[AuthContext, Depends(require_auth)],
    gmail: Service,
    cookie: Annotated[
        str | None, Depends(APIKeyCookie(name=SESSION_COOKIE, auto_error=False))
    ],
) -> AsyncIterator[Mailbox]:
    digest = session_digest(cookie)
    if digest is None:
        raise unauthenticated()
    await gmail.general.check(actor.tenant_id, actor.user_id)
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise AuthError(422, "VALIDATION_ERROR", "Duplicate query parameter.")
    owner = AuthorizationContext(actor.tenant_id, actor.user_id)
    try:
        connection = await current_connection(gmail.uow, actor, digest)
        yield Mailbox(gmail.mail, owner, MailCursor(gmail.cipher, owner, connection))
        if await current_connection(gmail.uow, actor, digest) != connection:
            raise reconnect()
    except PermissionError:
        raise unauthenticated() from None


# Function scope runs the final authorization check before sending the response.
User = Annotated[Mailbox, Depends(mailbox, scope="function")]
MailId = Annotated[
    str, Path(min_length=1, max_length=512, pattern=r"^[A-Za-z0-9_~-]+$")
]
router = APIRouter(
    prefix="/api/v1/mail",
    tags=["mail"],
    route_class=AuthRoute,
    responses={
        code: {
            "content": {
                "application/problem+json": {"schema": Problem.model_json_schema()}
            }
        }
        for code in (400, 401, 403, 404, 409, 422, 429, 500, 502, 503, 504)
    },
)


@router.get("/messages")
async def list_messages(
    user: User, filters: Annotated[ListParams, Query()]
) -> MessageList:
    query = filters.q.strip()
    scope = ("messages", filters.folder, query, str(filters.limit))
    page = await user.gateway.list_messages(
        user.owner,
        query=query,
        labels=() if filters.folder == "ALL" else (filters.folder,),
        limit=filters.limit,
        page_token=user.cursor.open(filters.cursor, scope),
        expected=user.cursor.connection,
    )
    cursor = user.cursor.seal(page.next_cursor, scope)
    return MessageList(
        items=page.items, next_cursor=cursor, has_more=cursor is not None
    )


@router.get("/messages/{id}")
async def get_message(id: MailId, user: User, request: Request) -> EmailMessage:
    if request.query_params:
        raise AuthError(422, "VALIDATION_ERROR", "Unexpected query parameter.")
    return await user.gateway.get_message(
        user.owner, id, expected=user.cursor.connection
    )


@router.get("/threads/{id}")
async def get_thread(
    id: MailId, user: User, filters: Annotated[ThreadParams, Query()]
) -> EmailThread:
    scope = ("thread", id, str(filters.limit))
    thread = await user.gateway.get_thread(
        user.owner,
        id,
        before=user.cursor.open(filters.cursor, scope),
        limit=filters.limit,
        expected=user.cursor.connection,
    )
    return replace(thread, next_cursor=user.cursor.seal(thread.next_cursor, scope))
