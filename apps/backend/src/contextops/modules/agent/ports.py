from typing import Protocol
from uuid import UUID

from .domain import DEFAULT_TITLE, AnswerStatus, Conversation, Message, Mode, Page


class ConversationRepository(Protocol):
    async def create(self, mode: Mode, title: str = DEFAULT_TITLE) -> Conversation: ...
    async def get(self, conversation_id: UUID) -> Conversation: ...
    async def rename(self, conversation_id: UUID, title: str) -> Conversation: ...
    async def list(
        self,
        *,
        q: str = "",
        mode: Mode | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[Conversation]: ...


class MessageRepository(Protocol):
    async def history(
        self, conversation_id: UUID, *, limit: int = 50, cursor: str | None = None
    ) -> Page[Message]: ...
    async def append_user(
        self, conversation_id: UUID, content: str, client_message_id: UUID
    ) -> Message: ...
    async def append_assistant(
        self,
        conversation_id: UUID,
        content: str,
        execution_id: UUID,
        *,
        answer_status: AnswerStatus | None = None,
        chunk_ids: tuple[UUID, ...] = (),
    ) -> Message: ...
