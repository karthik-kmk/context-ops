from dataclasses import dataclass
from datetime import datetime
from typing import Generic, Literal, TypeVar
from uuid import UUID

Mode = Literal["KNOWLEDGE", "AGENT"]
AnswerStatus = Literal["ANSWERED", "PARTIAL", "INSUFFICIENT_EVIDENCE"]
T = TypeVar("T")
DEFAULT_TITLE = "New conversation"


def checked_text(value: str, maximum: int) -> str:
    if not value.strip() or len(value) > maximum:
        raise ValueError(f"Expected nonblank text up to {maximum} characters")
    return value


@dataclass(frozen=True, slots=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class Conversation:
    id: UUID
    tenant_id: UUID
    user_id: UUID
    title: str
    mode: Mode
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime | None
    active_execution_id: UUID | None


@dataclass(frozen=True, slots=True)
class Source:
    document_id: UUID
    document_version_id: UUID
    chunk_id: UUID
    page_references: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Citation:
    citation_number: int
    source: Source | None
    gmail_message_id: str | None = None
    gmail_thread_id: str | None = None


@dataclass(frozen=True, slots=True)
class Message:
    id: UUID
    conversation_id: UUID
    sequence_number: int
    role: Literal["USER", "ASSISTANT"]
    content: str
    status: Literal["COMPLETED", "REDACTED"]
    answer_status: AnswerStatus | None
    execution_id: UUID | None
    client_message_id: UUID | None
    created_at: datetime
    citations: tuple[Citation, ...] = ()
