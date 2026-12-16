"""Provider-independent read contracts. Cursors stay inside the backend."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from contextops.shared.database import AuthorizationContext
from gmail_read.mail import Address as Address
from gmail_read.mail import Attachment as Attachment
from gmail_read.mail import EmailMessage as EmailMessage
from gmail_read.mail import EmailThread as EmailThread
from gmail_read.mail import MailPage as MailPage
from gmail_read.mail import Recipients as Recipients
from gmail_read.mail import Summary as Summary


@dataclass(frozen=True, slots=True)
class ConnectionRef:
    id: UUID
    version: int


class MailGatewayPort(Protocol):
    async def list_messages(
        self,
        owner: AuthorizationContext,
        *,
        query: str = "",
        labels: tuple[str, ...] = (),
        limit: int = 20,
        page_token: str | None = None,
        expected: ConnectionRef | None = None,
    ) -> MailPage: ...
    async def get_message(
        self,
        owner: AuthorizationContext,
        message_id: str,
        *,
        expected: ConnectionRef | None = None,
    ) -> EmailMessage: ...
    async def get_thread(
        self,
        owner: AuthorizationContext,
        thread_id: str,
        *,
        before: str | None = None,
        limit: int = 50,
        expected: ConnectionRef | None = None,
    ) -> EmailThread: ...
