"""Session-authorized inbox adapter with a single fenced token refresh."""

import asyncio
from typing import Awaitable, Callable, Protocol, TypeVar

import httpx
from pydantic import SecretStr

from contextops.modules.identity.auth import AuthError
from contextops.shared.database import AuthorizationContext
from gmail_read.provider import ProviderError, Read, private_read

from .mail import ConnectionRef, EmailMessage, EmailThread, MailPage
from .tokens import Access, reconnect

T = TypeVar("T")
OVERALL = 30.0


class Tokens(Protocol):
    async def access(
        self, owner: AuthorizationContext, rejected: Access | None = None
    ) -> Access: ...
    async def verify(self, owner: AuthorizationContext, access: Access) -> None: ...
    async def revoked(self, owner: AuthorizationContext, access: Access) -> None: ...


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

        access: Access
        lock = asyncio.Lock()
        refreshed = False
        failed = False

        async def refresh(sent: SecretStr) -> SecretStr:
            nonlocal access, refreshed, failed
            async with lock:
                if failed:
                    raise AuthError(
                        503, "GMAIL_UNAVAILABLE", "Gmail is temporarily unavailable."
                    )
                if sent is not access.token:
                    return access.token
                if refreshed:
                    await self.tokens.revoked(owner, access)
                    raise reconnect()
                failed = True
                replacement = await self.tokens.access(owner, access)
                if (replacement.connection_id, replacement.connection_version) != (
                    access.connection_id,
                    access.connection_version,
                ):
                    raise reconnect()
                access = replacement
                failed = False
                refreshed = True
                return access.token

        try:
            async with asyncio.timeout_at(deadline):
                access = await self.tokens.access(owner)
                if expected and expected != ConnectionRef(
                    access.connection_id, access.connection_version
                ):
                    raise reconnect()
                read = Read(self.http, access.token, deadline, self.metadata, refresh)
                result = await private_read(operation(read), deadline)
                await self.tokens.verify(owner, access)
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                return result
        except TimeoutError:
            raise AuthError(504, "GMAIL_TIMEOUT", "Gmail timed out.") from None
        except ProviderError as exc:
            raise AuthError(exc.status, exc.code, exc.detail) from None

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
        return await self._run(
            owner,
            lambda read: read.list_messages(
                query=query, labels=labels, limit=limit, page_token=page_token
            ),
            expected,
        )

    async def get_message(
        self,
        owner: AuthorizationContext,
        message_id: str,
        *,
        expected: ConnectionRef | None = None,
    ) -> EmailMessage:
        return await self._run(
            owner, lambda read: read.get_message(message_id), expected
        )

    async def get_thread(
        self,
        owner: AuthorizationContext,
        thread_id: str,
        *,
        before: str | None = None,
        limit: int = 50,
        expected: ConnectionRef | None = None,
    ) -> EmailThread:
        return await self._run(
            owner,
            lambda read: read.get_thread(thread_id, before=before, limit=limit),
            expected,
        )
