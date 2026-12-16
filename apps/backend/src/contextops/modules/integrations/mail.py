"""Provider-independent read contracts. Cursors stay inside the backend."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from contextops.shared.database import AuthorizationContext


@dataclass(frozen=True, slots=True, repr=False)
class Address:
    name: str
    email: str


@dataclass(frozen=True, slots=True, repr=False)
class Recipients:
    to: tuple[Address, ...]
    cc: tuple[Address, ...]
    bcc: tuple[Address, ...]


@dataclass(frozen=True, slots=True, repr=False)
class Attachment:
    filename: str
    mime_type: str
    size: int


@dataclass(frozen=True, slots=True, repr=False)
class Summary:
    id: str
    thread_id: str
    sender: Address | None
    subject: str
    snippet: str
    received_at: datetime
    labels: tuple[str, ...]
    is_unread: bool
    has_attachments: bool


@dataclass(frozen=True, slots=True, repr=False)
class EmailMessage(Summary):
    recipients: Recipients
    body_text: str
    body_truncated: bool
    attachments: tuple[Attachment, ...]
    body_html: None = None


@dataclass(frozen=True, slots=True, repr=False)
class EmailThread:
    id: str
    subject: str
    message_count: int
    messages: tuple[EmailMessage, ...]
    truncated: bool
    next_cursor: str | None


@dataclass(frozen=True, slots=True, repr=False)
class MailPage:
    items: tuple[Summary, ...]
    next_cursor: str | None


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
