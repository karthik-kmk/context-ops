"""Execution-bound reads over the private stateless MCP endpoint."""

import asyncio
import json
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr

from contextops.modules.identity.auth import AuthError
from contextops.shared.database import AuthorizationContext
from gmail_read.contracts import (
    TOOLS,
    Conversation,
    Error,
    Get,
    Header,
    Message,
    Page,
    Search,
    Thread,
)
from gmail_read.provider import OVERALL
from gmail_read.writes import WRITE_TOOLS

from .gmail import Tokens
from .grants import GrantIssuer
from .mail import (
    ConnectionRef,
    EmailMessage,
    EmailThread,
    MailGatewayPort,
    MailPage,
    Summary,
)
from .tokens import Access, reconnect

ENDPOINT = "http://gmail-mcp:8000/mcp"
STATUS = {
    "GMAIL_MESSAGE_NOT_FOUND": 404,
    "GMAIL_THREAD_NOT_FOUND": 404,
    "GMAIL_SCOPE_INSUFFICIENT": 409,
    "GMAIL_RATE_LIMITED": 429,
    "GMAIL_TIMEOUT": 504,
    "GMAIL_UNAVAILABLE": 503,
    "INVALID_MAIL_CURSOR": 400,
    "VALIDATION_ERROR": 422,
    "INVALID_GRANT": 403,
}


@dataclass(repr=False)
class RequestTransport(httpx.AsyncBaseTransport):
    """Borrow the lifespan pool, with one isolated SDK session per attempt."""

    pool: httpx.AsyncBaseTransport
    discovery: SecretStr
    grant: SecretStr
    token: SecretStr

    called: bool = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url != httpx.URL(ENDPOINT) or request.method != "POST":
            raise ValueError("Unexpected MCP destination")
        method = json.loads(request.content)["method"]
        request.headers.pop("cookie", None)
        request.headers["X-Request-ID"] = str(uuid4())
        if method == "tools/call":
            if self.called:
                raise PermissionError("Duplicate tool invocation")
            self.called = True
            request.headers["Authorization"] = "Bearer " + self.grant.get_secret_value()
            request.headers["X-Gmail-Access-Token"] = self.token.get_secret_value()
        elif method in ("initialize", "notifications/initialized", "tools/list"):
            request.headers["Authorization"] = (
                "Bearer " + self.discovery.get_secret_value()
            )
        else:
            raise ValueError("Unexpected MCP request")
        try:
            return await self.pool.handle_async_request(request)
        finally:
            request.headers.pop("Authorization", None)
            request.headers.pop("X-Gmail-Access-Token", None)


async def discover(session: ClientSession) -> None:
    listing = await session.list_tools()
    expected = TOOLS | WRITE_TOOLS
    if listing.nextCursor is not None or sorted(
        t.name for t in listing.tools
    ) != sorted(expected):
        raise ValueError("Unexpected MCP tools")
    for tool in listing.tools:
        params, result = expected[tool.name]
        if (
            tool.inputSchema != params.model_json_schema()
            or tool.outputSchema != result.model_json_schema()
        ):
            raise ValueError("Unexpected MCP schema")


@dataclass(frozen=True, repr=False)
class MailClient:
    pool: httpx.AsyncBaseTransport
    discovery: SecretStr
    issuer: GrantIssuer
    tokens: Tokens

    def for_execution(
        self, owner: AuthorizationContext, execution_id: UUID
    ) -> MailGatewayPort:
        if not isinstance(execution_id, UUID):
            raise PermissionError("Execution required")
        return ExecutionMail(self, owner, execution_id)

    async def invoke(
        self,
        operation: str,
        args: dict[str, str | int | None],
        grant: SecretStr,
        access: Access,
    ) -> Message | Page | Conversation | Error:
        if operation not in TOOLS:
            raise AuthError(
                502, "GMAIL_INVALID_RESPONSE", "Invalid mail service response."
            )
        transport = RequestTransport(self.pool, self.discovery, grant, access.token)
        try:
            async with httpx.AsyncClient(
                transport=transport, trust_env=False, timeout=OVERALL
            ) as http:
                async with streamable_http_client(
                    ENDPOINT, http_client=http
                ) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        await discover(session)
                        reply = await session.call_tool(operation, args)
                        payload = json.dumps(reply.structuredContent)
                        if reply.isError:
                            return Error.model_validate_json(payload)
                        return TOOLS[operation][1].model_validate_json(payload).data
        except Exception:
            # SDK task groups may include response bodies and validation inputs.
            raise AuthError(
                502, "GMAIL_INVALID_RESPONSE", "Invalid mail service response."
            ) from None


def summary(item: Header) -> Summary:
    return Summary(
        item.message_id,
        item.thread_id,
        item.sender,
        item.subject,
        item.snippet,
        item.received_at,
        item.labels,
        item.is_unread,
        item.has_attachments,
    )


def message(item: Message) -> EmailMessage:
    return EmailMessage(
        item.message_id,
        item.thread_id,
        item.sender,
        item.subject,
        item.snippet,
        item.received_at,
        item.labels,
        item.is_unread,
        item.has_attachments,
        item.recipients,
        item.body_text,
        item.body_truncated,
        item.attachments,
    )


@dataclass(frozen=True, repr=False)
class ExecutionMail:
    client: MailClient
    owner: AuthorizationContext
    execution_id: UUID

    async def _read(
        self,
        owner: AuthorizationContext,
        operation: str,
        params: Search | Get | Thread,
        expected: ConnectionRef | None,
    ) -> Message | Page | Conversation:
        if owner != self.owner:
            raise PermissionError("Wrong execution owner")
        issuer = self.client.issuer
        tokens = self.client.tokens
        args = params.model_dump()
        try:
            async with asyncio.timeout(OVERALL):
                await issuer.check_execution(owner, self.execution_id)
                access = await tokens.access(owner)
                connection = ConnectionRef(
                    access.connection_id, access.connection_version
                )
                if expected and expected != connection:
                    raise reconnect()
                for attempt in range(2):
                    grant = await issuer.issue(
                        owner, access, operation, args, self.execution_id
                    )
                    result = await self.client.invoke(operation, args, grant, access)
                    await tokens.verify(owner, access)
                    await issuer.verify(owner, access, self.execution_id)
                    if not isinstance(result, Error):
                        return result
                    code = result.error.code
                    if (
                        code != "GMAIL_TOKEN_REJECTED"
                        or result.error.outcome != "NOT_EXECUTED"
                    ):
                        raise AuthError(
                            STATUS.get(code, 502),
                            code if code in STATUS else "GMAIL_INVALID_RESPONSE",
                            "Gmail read failed.",
                        )
                    if attempt:
                        await tokens.revoked(owner, access)
                        raise reconnect()
                    access = await tokens.access(owner, access)
                    if (
                        ConnectionRef(access.connection_id, access.connection_version)
                        != connection
                    ):
                        raise reconnect()
        except TimeoutError:
            raise AuthError(504, "GMAIL_TIMEOUT", "Gmail timed out.") from None
        raise reconnect()

    async def list_messages(
        self,
        owner: AuthorizationContext,
        *,
        query: str = "",
        labels: tuple[str, ...] = (),
        limit: int = 10,
        page_token: str | None = None,
        expected: ConnectionRef | None = None,
    ) -> MailPage:
        if labels:
            raise ValueError("MCP search accepts Gmail query filters only")
        data = await self._read(
            owner,
            "search_emails",
            Search(query=query, limit=limit, page_token=page_token),
            expected,
        )
        if not isinstance(data, Page) or len(data.messages) > limit:
            raise AuthError(502, "GMAIL_INVALID_RESPONSE", "Invalid mail page.")
        return MailPage(tuple(summary(m) for m in data.messages), data.next_page_token)

    async def get_message(
        self,
        owner: AuthorizationContext,
        message_id: str,
        *,
        expected: ConnectionRef | None = None,
    ) -> EmailMessage:
        data = await self._read(
            owner, "get_email", Get(message_id=message_id), expected
        )
        if not isinstance(data, Message) or data.message_id != message_id:
            raise AuthError(502, "GMAIL_INVALID_RESPONSE", "Invalid mail message.")
        return message(data)

    async def get_thread(
        self,
        owner: AuthorizationContext,
        thread_id: str,
        *,
        before: str | None = None,
        limit: int = 20,
        expected: ConnectionRef | None = None,
    ) -> EmailThread:
        data = await self._read(
            owner,
            "get_email_thread",
            Thread(thread_id=thread_id, page_token=before, limit=limit),
            expected,
        )
        if (
            not isinstance(data, Conversation)
            or data.thread_id != thread_id
            or len(data.messages) > limit
            or any(m.thread_id != thread_id for m in data.messages)
        ):
            raise AuthError(502, "GMAIL_INVALID_RESPONSE", "Invalid mail thread.")
        return EmailThread(
            thread_id,
            data.subject,
            data.message_count,
            tuple(message(m) for m in data.messages),
            data.truncated,
            data.next_page_token,
        )
