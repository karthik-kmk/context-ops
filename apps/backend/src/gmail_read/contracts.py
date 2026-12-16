"""Strict MCP wire schemas shared by the two runtimes."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .mail import Address, Attachment, Recipients
from .mime import BODY_LIMIT, Identifier

Limit = Annotated[int, Field(ge=1, le=50)]
Cursor = Annotated[str, Field(min_length=1, max_length=4096)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Search(Model):
    query: str = Field(max_length=2000, pattern=r"^[^\x00-\x1f\x7f]*$")
    limit: Limit = 10
    page_token: Cursor | None = None


class Get(Model):
    message_id: Identifier


class Thread(Model):
    thread_id: Identifier
    limit: Limit = 20
    page_token: Identifier | None = None


class Header(Model):
    message_id: Identifier
    thread_id: Identifier
    sender: Address | None
    subject: str
    snippet: str
    received_at: datetime
    labels: tuple[str, ...]
    is_unread: bool
    has_attachments: bool


class Message(Header):
    recipients: Recipients
    body_text: str
    body_truncated: bool
    attachments: tuple[Attachment, ...]

    @field_validator("body_text")
    @classmethod
    def bounded(cls, value: str) -> str:
        if len(value.encode()) > BODY_LIMIT:
            raise ValueError("Message too large")
        return value


class Page(Model):
    messages: tuple[Header, ...] = Field(max_length=50)
    next_page_token: Cursor | None


class Conversation(Model):
    thread_id: Identifier
    subject: str
    message_count: int = Field(ge=1)
    messages: tuple[Message, ...] = Field(min_length=1, max_length=50)
    truncated: bool
    next_page_token: Identifier | None


class Failure(Model):
    code: str
    message: str
    retryable: bool
    outcome: Literal["NOT_EXECUTED", "CONFIRMED", "UNKNOWN"]


class Error(Model):
    status: Literal["ERROR"] = "ERROR"
    error: Failure


class Success[T](Model):
    status: Literal["SUCCESS"] = "SUCCESS"
    data: T
    warnings: list[Literal["BODY_TRUNCATED", "THREAD_TRUNCATED"]] = Field(
        default_factory=list
    )


TOOLS: dict[
    str,
    tuple[
        type[Search] | type[Get] | type[Thread],
        type[Success[Message]] | type[Success[Page]] | type[Success[Conversation]],
    ],
] = {
    "search_emails": (Search, Success[Page]),
    "get_email": (Get, Success[Message]),
    "get_email_thread": (Thread, Success[Conversation]),
}
