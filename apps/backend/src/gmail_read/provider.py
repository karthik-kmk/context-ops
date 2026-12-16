import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.errors import MessageError
from email.utils import parsedate_to_datetime
from typing import Awaitable, Callable

import httpx
from pydantic import BaseModel, Field, SecretStr, TypeAdapter

from .mail import EmailMessage, EmailThread, MailPage, Summary
from .mime import DEPTH, Identifier, RawMessage, message, normalize

ROOT = "https://gmail.googleapis.com/gmail/v1/users/me/"
ID = TypeAdapter(Identifier)
OVERALL = 30.0
REQUEST = 15.0
MAX_BYTES = 12 * 1024 * 1024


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


class ProviderError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def timeout() -> ProviderError:
    return ProviderError(504, "GMAIL_TIMEOUT", "Gmail timed out.")


def invalid() -> ProviderError:
    return ProviderError(502, "GMAIL_INVALID_RESPONSE", "Invalid Gmail response.")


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
    token: SecretStr
    deadline: float
    metadata: asyncio.Semaphore
    refresh: Callable[[SecretStr], Awaitable[SecretStr]] | None = None
    remaining: int = MAX_BYTES

    async def get(self, path: str, params: list[tuple[str, str]]) -> bytes:
        attempt = 0
        while True:
            sent = self.token
            retry = None
            status = 503
            try:
                async with asyncio.timeout(REQUEST):
                    async with self.http.stream(
                        "GET",
                        ROOT + path,
                        params=tuple(params),
                        headers={
                            "Authorization": "Bearer " + sent.get_secret_value(),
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
                if self.refresh is None:
                    raise ProviderError(
                        401, "GMAIL_TOKEN_REJECTED", "Gmail rejected the token."
                    )
                self.token = await self.refresh(sent)
                continue
            if status == 404:
                resource = "THREAD" if path.startswith("threads/") else "MESSAGE"
                raise ProviderError(
                    404, f"GMAIL_{resource}_NOT_FOUND", "Mail not found."
                )
            if status == 403:
                raise ProviderError(409, "GMAIL_SCOPE_INSUFFICIENT", "Reconnect Gmail.")
            if status == 400 and any(name == "pageToken" for name, _ in params):
                raise ProviderError(400, "INVALID_MAIL_CURSOR", "Invalid mail cursor.")
            if status == 400:
                raise ProviderError(422, "VALIDATION_ERROR", "Invalid mail request.")
            if status not in (408, 429, 500, 502, 503, 504):
                raise invalid()
            delay = retry_delay(retry, attempt)
            if (
                attempt >= 2
                or delay >= self.deadline - asyncio.get_running_loop().time()
            ):
                if status == 429:
                    raise ProviderError(
                        429, "GMAIL_RATE_LIMITED", "Try Gmail again later."
                    )
                if status in (408, 504):
                    raise timeout()
                raise ProviderError(
                    503, "GMAIL_UNAVAILABLE", "Gmail is temporarily unavailable."
                )
            await asyncio.sleep(delay)
            attempt += 1

    async def list_messages(
        self,
        *,
        query: str = "",
        labels: tuple[str, ...] = (),
        limit: int = 20,
        page_token: str | None = None,
    ) -> MailPage:
        if (
            not 1 <= limit <= 50
            or len(query) > 4096
            or len(labels) > 50
            or any(len(label) > 256 for label in labels)
        ):
            raise ValueError("Invalid Gmail list arguments")
        if page_token is not None and not 1 <= len(page_token) <= 4096:
            raise ProviderError(400, "INVALID_MAIL_CURSOR", "Invalid mail cursor.")
        params = [("maxResults", str(limit))]
        if query:
            params.append(("q", query))
        params.extend(("labelIds", label) for label in labels)
        if page_token:
            params.append(("pageToken", page_token))

        listing = Listing.model_validate_json(await self.get("messages", params))
        if len(listing.messages) > limit:
            raise invalid()

        async def fetch(ref: Reference) -> Summary:
            async with self.metadata:
                raw = RawMessage.model_validate_json(
                    await self.get(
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

    async def get_message(
        self,
        message_id: str,
    ) -> EmailMessage:
        raw = RawMessage.model_validate_json(
            await self.get(
                "messages/" + ID.validate_python(message_id), [("format", "full")]
            )
        )
        if raw.id != message_id:
            raise invalid()
        return message(raw)

    async def get_thread(
        self,
        thread_id: str,
        *,
        before: str | None = None,
        limit: int = 50,
    ) -> EmailThread:
        if not 1 <= limit <= 50:
            raise ValueError("Invalid thread limit")

        thread = Thread.model_validate_json(
            await self.get(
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
                raise ProviderError(400, "INVALID_MAIL_CURSOR", "Invalid mail cursor.")
        items = tuple(message(m) for m in ordered[max(0, end - limit) : end])
        return EmailThread(
            thread_id,
            items[0].subject,
            len(ordered),
            items,
            end > limit,
            items[0].id if end > limit else None,
        )


async def private_read[T](operation: Awaitable[T], deadline: float) -> T:
    marker = _private.set(True)
    try:
        async with asyncio.timeout_at(deadline):
            result = await operation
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
