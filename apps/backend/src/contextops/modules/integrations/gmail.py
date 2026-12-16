"""Read-only Gmail REST adapter. Each operation owns its authorization and budget."""

import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.errors import MessageError
from email.utils import parsedate_to_datetime
from typing import Awaitable, Callable, Protocol, TypeVar

import httpx
from pydantic import BaseModel, Field, TypeAdapter

from contextops.modules.identity.auth import AuthError
from contextops.shared.database import AuthorizationContext

from .mail import ConnectionRef, EmailMessage, EmailThread, MailPage, Summary
from .mime import DEPTH, Identifier, RawMessage, message, normalize
from .tokens import Access, reconnect

ROOT = "https://gmail.googleapis.com/gmail/v1/users/me/"
ID = TypeAdapter(Identifier)
OVERALL = 30.0
REQUEST = 15.0
MAX_BYTES = 12 * 1024 * 1024
T = TypeVar("T")

# HTTPX logs the entire URL including q and pageToken at INFO. Only suppress
# transport records in the context of this private mailbox operation.
_private = ContextVar("gmail_read", default=False)
logging.getLogger("httpx").addFilter(lambda record: not _private.get())


def metadata_fields() -> str:
    part = "mimeType,filename,headers,body(size,attachmentId)"
    tree = part
    for _ in range(DEPTH):
        tree = f"{part},parts({tree})"
    return f"id,threadId,labelIds,snippet,internalDate,payload({tree})"


class Reference(BaseModel):
    id: Identifier
    threadId: Identifier


class Listing(BaseModel):
    messages: list[Reference] = Field(default_factory=list, max_length=50)
    nextPageToken: str | None = Field(default=None, min_length=1, max_length=4096)


class Thread(BaseModel):
    id: Identifier
    messages: list[RawMessage] = Field(min_length=1, max_length=5000)


class Tokens(Protocol):
    async def access(
        self, owner: AuthorizationContext, rejected: Access | None = None
    ) -> Access: ...
    async def verify(self, owner: AuthorizationContext, access: Access) -> None: ...
    async def revoked(self, owner: AuthorizationContext, access: Access) -> None: ...


def timeout() -> AuthError:
    return AuthError(504, "GMAIL_TIMEOUT", "Gmail timed out.")


def invalid() -> AuthError:
    return AuthError(502, "GMAIL_INVALID_RESPONSE", "Invalid Gmail response.")


def retry_delay(header: str | None, attempt: int) -> float:
    if header:
        try:
            if header.isascii() and header.isdigit():
                return float(header)
            return max(
                0.0, (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds()
            )
        except (TypeError, ValueError, OverflowError):
            pass
    return 0.25 * (1 << attempt)


@dataclass(repr=False)
class Read:
    http: httpx.AsyncClient
    tokens: Tokens
    owner: AuthorizationContext
    access: Access
    deadline: float
    remaining: int = MAX_BYTES
    refreshed: bool = False
    failed: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def unauthorized(self, sent: Access) -> None:
        async with self.lock:
            if self.failed:
                raise AuthError(
                    503, "GMAIL_UNAVAILABLE", "Gmail is temporarily unavailable."
                )
            if sent is not self.access:
                return
            if self.refreshed:
                await self.tokens.revoked(self.owner, sent)
                raise reconnect()
            self.failed = True
            self.access = await self.tokens.access(self.owner, sent)
            if (self.access.connection_id, self.access.connection_version) != (
                sent.connection_id,
                sent.connection_version,
            ):
                raise reconnect()
            self.failed = False
            self.refreshed = True

    async def get(self, path: str, params: list[tuple[str, str]]) -> bytes:
        attempt = 0
        while True:
            sent = self.access
            retry = None
            status = 503
            try:
                async with asyncio.timeout(REQUEST):
                    async with self.http.stream(
                        "GET",
                        ROOT + path,
                        params=tuple(params),
                        headers={
                            "Authorization": "Bearer " + sent.token.get_secret_value(),
                            "Accept-Encoding": "identity",
                        },
                        follow_redirects=False,
                        timeout=REQUEST,
                    ) as response:
                        status = response.status_code
                        if status == 200:
                            if (
                                response.headers.get("content-encoding", "identity")
                                != "identity"
                            ):
                                raise invalid()
                            data = bytearray()
                            async for chunk in response.aiter_bytes():
                                self.remaining -= len(chunk)
                                if self.remaining < 0:
                                    raise invalid()
                                data.extend(chunk)
                            return bytes(data)
                        retry = response.headers.get("retry-after")
            except (httpx.TimeoutException, TimeoutError):
                status = 504
            except httpx.TransportError:
                status = 503
            if status == 401:
                await self.unauthorized(sent)
                continue
            if status == 404:
                resource = "THREAD" if path.startswith("threads/") else "MESSAGE"
                raise AuthError(404, f"GMAIL_{resource}_NOT_FOUND", "Mail not found.")
            if status == 403:
                raise AuthError(409, "GMAIL_SCOPE_INSUFFICIENT", "Reconnect Gmail.")
            if status == 400 and any(name == "pageToken" for name, _ in params):
                raise AuthError(400, "INVALID_MAIL_CURSOR", "Invalid mail cursor.")
            if status == 400:
                raise AuthError(422, "VALIDATION_ERROR", "Invalid mail request.")
            if status not in (408, 429, 500, 502, 503, 504):
                raise invalid()
            delay = retry_delay(retry, attempt)
            if (
                attempt >= 2
                or delay >= self.deadline - asyncio.get_running_loop().time()
            ):
                if status == 429:
                    raise AuthError(429, "GMAIL_RATE_LIMITED", "Try Gmail again later.")
                if status in (408, 504):
                    raise timeout()
                raise AuthError(
                    503, "GMAIL_UNAVAILABLE", "Gmail is temporarily unavailable."
                )
            await asyncio.sleep(delay)
            attempt += 1


class GmailGateway:
    def __init__(self, http: httpx.AsyncClient, tokens: Tokens):
        self.http = http
        self.tokens = tokens
        self.metadata = asyncio.Semaphore(5)

    async def _run(
        self,
        owner: AuthorizationContext,
        operation: Callable[[Read], Awaitable[T]],
        expected: ConnectionRef | None,
    ) -> T:
        deadline = asyncio.get_running_loop().time() + OVERALL
        marker = _private.set(True)
        try:
            async with asyncio.timeout_at(deadline):
                read = Read(
                    self.http,
                    self.tokens,
                    owner,
                    await self.tokens.access(owner),
                    deadline,
                )
                if expected and expected != ConnectionRef(
                    read.access.connection_id, read.access.connection_version
                ):
                    raise reconnect()
                result = await operation(read)
                await self.tokens.verify(owner, read.access)
                if asyncio.get_running_loop().time() >= deadline:
                    raise timeout()
                return result
        except TimeoutError:
            raise timeout() from None
        except (
            ValueError,
            TypeError,
            OverflowError,
            RecursionError,
            AssertionError,
            LookupError,
            httpx.HTTPError,
            MessageError,
        ):
            raise invalid() from None
        finally:
            _private.reset(marker)

    async def list_messages(
        self,
        owner: AuthorizationContext,
        *,
        query: str = "",
        labels: tuple[str, ...] = (),
        limit: int = 20,
        page_token: str | None = None,
        expected: ConnectionRef | None = None,
    ) -> MailPage:
        if (
            not 1 <= limit <= 50
            or len(query) > 4096
            or len(labels) > 50
            or any(len(label) > 256 for label in labels)
        ):
            raise ValueError("Invalid Gmail list arguments")
        if page_token is not None and not 1 <= len(page_token) <= 4096:
            raise AuthError(400, "INVALID_MAIL_CURSOR", "Invalid mail cursor.")
        params = [("maxResults", str(limit))]
        if query:
            params.append(("q", query))
        params.extend(("labelIds", label) for label in labels)
        if page_token:
            params.append(("pageToken", page_token))

        async def run(read: Read) -> MailPage:
            listing = Listing.model_validate_json(await read.get("messages", params))
            if len(listing.messages) > limit:
                raise invalid()

            async def fetch(ref: Reference) -> Summary:
                async with self.metadata:
                    raw = RawMessage.model_validate_json(
                        await read.get(
                            "messages/" + ref.id,
                            [("format", "full"), ("fields", metadata_fields())],
                        )
                    )
                    if raw.id != ref.id or raw.threadId != ref.threadId:
                        raise invalid()
                    return normalize(raw, summary=True)

            tasks = [asyncio.create_task(fetch(ref)) for ref in listing.messages]
            try:
                items = await asyncio.gather(*tasks)
                return MailPage(tuple(items), listing.nextPageToken)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        return await self._run(owner, run, expected)

    async def get_message(
        self,
        owner: AuthorizationContext,
        message_id: str,
        *,
        expected: ConnectionRef | None = None,
    ) -> EmailMessage:
        async def run(read: Read) -> EmailMessage:
            raw = RawMessage.model_validate_json(
                await read.get(
                    "messages/" + ID.validate_python(message_id), [("format", "full")]
                )
            )
            if raw.id != message_id:
                raise invalid()
            return message(raw)

        return await self._run(owner, run, expected)

    async def get_thread(
        self,
        owner: AuthorizationContext,
        thread_id: str,
        *,
        before: str | None = None,
        limit: int = 50,
        expected: ConnectionRef | None = None,
    ) -> EmailThread:
        if not 1 <= limit <= 50:
            raise ValueError("Invalid thread limit")

        async def run(read: Read) -> EmailThread:
            thread = Thread.model_validate_json(
                await read.get(
                    "threads/" + ID.validate_python(thread_id), [("format", "full")]
                )
            )
            if thread.id != thread_id or any(
                m.threadId != thread_id for m in thread.messages
            ):
                raise invalid()
            ordered = sorted(thread.messages, key=lambda m: m.received)
            end = len(ordered)
            if before is not None:
                end = next((i for i, m in enumerate(ordered) if m.id == before), 0)
                if not end:
                    raise AuthError(400, "INVALID_MAIL_CURSOR", "Invalid mail cursor.")
            items = tuple(message(m) for m in ordered[max(0, end - limit) : end])
            return EmailThread(
                thread_id,
                items[0].subject,
                len(ordered),
                items,
                end > limit,
                items[0].id if end > limit else None,
            )

        return await self._run(owner, run, expected)
