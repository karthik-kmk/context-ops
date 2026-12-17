"""Repositories bound to the caller's UnitOfWork.authenticated session."""

from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.modules.retrieval.prompt import History, HistoryTurn

from .cursor import Cursor
from .domain import (
    DEFAULT_TITLE,
    AnswerStatus,
    Citation,
    Conversation,
    Message,
    Mode,
    Page,
    Source,
    checked_text,
)

_CONVERSATIONS = """
SELECT c.id,c.tenant_id,c.user_id,c.title,c.mode,c.created_at,c.updated_at,c.last_message_at,
       e.id AS active_execution_id
FROM agent.conversations c
LEFT JOIN agent.executions e ON e.conversation_id=c.id
 AND e.status IN ('QUEUED','RUNNING','AWAITING_APPROVAL','AWAITING_ACTION')
WHERE c.deleted_at IS NULL AND identity.is_active_employee()
"""
_FIELDS = """id,conversation_id,sequence_number,role,content,status,answer_status,
           execution_id,client_message_id,created_at"""
# Authorized projection shared by finalization and historical reads.
_SOURCES = """
SELECT k.id AS chunk_id,d.id AS document_id,v.id AS document_version_id,k.page_references
FROM knowledge.documents d
JOIN knowledge.document_versions v ON v.document_id=d.id AND v.id=d.active_version_id
JOIN knowledge.document_chunks k ON k.document_version_id=v.id
WHERE d.tenant_id=identity.current_tenant_id() AND d.deleted_at IS NULL
 AND (d.visibility='COMPANY' OR (d.visibility='PRIVATE' AND d.owner_user_id=identity.current_user_id()))
 AND v.status='READY' AND identity.is_active_employee()
"""


def _validate_limit(limit: int) -> None:
    if not 1 <= limit <= 100:
        raise ValueError("Page size must be between 1 and 100")


class PostgresChatRepository:
    def __init__(self, session: AsyncSession, cursor_key: bytes):
        self.session = session
        self.key = cursor_key

    async def create(self, mode: Mode, title: str = DEFAULT_TITLE) -> Conversation:
        result = await self.session.execute(
            text("""
            INSERT INTO agent.conversations(tenant_id,user_id,title,mode)
            SELECT identity.current_tenant_id(),identity.current_user_id(),:title,:mode
            WHERE identity.is_active_employee() RETURNING id
        """),
            dict(title=checked_text(title, 200), mode=mode),
        )
        identifier = result.scalar_one_or_none()
        if identifier is None:
            raise PermissionError("Inactive caller")
        return await self.get(identifier)

    async def get(self, conversation_id: UUID) -> Conversation:
        row = (
            (
                await self.session.execute(
                    text(_CONVERSATIONS + " AND c.id=:id"), {"id": conversation_id}
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise LookupError("Conversation not found")
        return Conversation(**row)

    async def rename(self, conversation_id: UUID, title: str) -> Conversation:
        await self.session.execute(
            text("""
            UPDATE agent.conversations SET title=:title,updated_at=statement_timestamp()
            WHERE id=:id AND deleted_at IS NULL AND identity.is_active_employee()
        """),
            dict(id=conversation_id, title=checked_text(title, 200)),
        )
        return await self.get(conversation_id)

    async def list(
        self,
        *,
        q: str = "",
        mode: Mode | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[Conversation]:
        _validate_limit(limit)
        owner = (
            await self.session.execute(
                text("""
            SELECT identity.current_tenant_id(),identity.current_user_id()
            WHERE identity.is_active_employee()
        """)
            )
        ).one_or_none()
        if owner is None:
            raise PermissionError("Inactive caller")
        codec = Cursor(self.key, owner[0], owner[1], "list", q, mode)
        params: dict[str, object] = dict(q=q, mode=mode, count=limit + 1)
        query = (
            _CONVERSATIONS
            + """
            AND strpos(lower(c.title),lower(:q))>0
            AND (CAST(:mode AS text) IS NULL OR c.mode=:mode)
        """
        )
        if cursor is not None:
            stamp, identifier = codec.decode(cursor).split("|")
            params.update(
                stamp=datetime.fromisoformat(stamp), identifier=UUID(identifier)
            )
            query += " AND (coalesce(c.last_message_at,c.created_at),c.id)<(:stamp,:identifier)"
        query += " ORDER BY coalesce(c.last_message_at,c.created_at) DESC,c.id DESC LIMIT :count"
        rows = (await self.session.execute(text(query), params)).mappings().all()
        items = tuple(Conversation(**row) for row in rows[:limit])
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            activity = last.last_message_at or last.created_at
            next_cursor = codec.encode(f"{activity.isoformat()}|{last.id}")
        return Page(items, next_cursor)

    async def append_user(
        self, conversation_id: UUID, content: str, client_message_id: UUID
    ) -> Message:
        return await self._append(
            conversation_id,
            checked_text(content, 8000),
            "USER",
            client_message_id,
            None,
            None,
        )

    async def append_assistant(
        self,
        conversation_id: UUID,
        content: str,
        execution_id: UUID,
        *,
        answer_status: AnswerStatus | None = None,
        chunk_ids: tuple[UUID, ...] = (),
        citation_numbers: tuple[int, ...] = (),
    ) -> Message:
        if not content.strip() or execution_id is None:
            raise ValueError("Expected a final answer and execution")
        async with self.session.begin_nested():
            message = await self._append(
                conversation_id, content, "ASSISTANT", None, execution_id, answer_status
            )
            if chunk_ids:
                rows = await self.session.execute(
                    text(f"""
                    INSERT INTO agent.message_citations
                     (tenant_id,user_id,message_id,citation_number,document_id,document_version_id,chunk_id,page_references)
                    SELECT identity.current_tenant_id(),identity.current_user_id(),:message,
                           requested.number,s.document_id,s.document_version_id,s.chunk_id,s.page_references
                    FROM unnest(CAST(:chunks AS uuid[]),CAST(:numbers AS integer[])) AS requested(chunk_id,number)
                    JOIN ({_SOURCES}) s USING(chunk_id)
                    RETURNING citation_number
                """),
                    dict(
                        message=message.id,
                        chunks=list(chunk_ids),
                        numbers=list(citation_numbers or range(1, len(chunk_ids) + 1)),
                    ),
                )
                if len(rows.all()) != len(chunk_ids):
                    raise PermissionError("Citation unavailable")
                return (await self._with_citations((message,)))[0]
            return message

    async def _append(
        self,
        conversation_id: UUID,
        content: str,
        role: Literal["USER", "ASSISTANT"],
        client: UUID | None,
        execution: UUID | None,
        answer: AnswerStatus | None,
    ) -> Message:
        # The update locks the parent and allocates the sequence in the same statement.
        result = await self.session.execute(
            text(f"""
            WITH parent AS (
                UPDATE agent.conversations
                SET next_message_sequence=next_message_sequence+1,
                    updated_at=clock_timestamp(),last_message_at=clock_timestamp(),
                    title=CASE WHEN next_message_sequence=1 AND title=:default AND :role='USER'
                               THEN :title ELSE title END
                WHERE id=:id AND deleted_at IS NULL AND identity.is_active_employee()
                RETURNING tenant_id,user_id,id,next_message_sequence-1 AS seq,last_message_at
            )
            INSERT INTO agent.messages(tenant_id,user_id,conversation_id,sequence_number,
                role,content,status,client_message_id,execution_id,answer_status,created_at)
            SELECT tenant_id,user_id,id,seq,:role,:content,'COMPLETED',:client,:execution,:answer,last_message_at
            FROM parent RETURNING {_FIELDS}
        """),
            dict(
                id=conversation_id,
                role=role,
                default=DEFAULT_TITLE,
                title=" ".join(content.split())[:200],
                content=content,
                client=client,
                execution=execution,
                answer=answer,
            ),
        )
        row = result.mappings().one_or_none()
        if row is None:
            raise LookupError("Conversation not found")
        return Message(**row)

    async def question_context(
        self, conversation_id: UUID, message_id: UUID
    ) -> tuple[str, History]:
        return await self.load_context(
            self.session, conversation_id, message_id, "KNOWLEDGE"
        )

    @staticmethod
    async def load_context(
        session: AsyncSession, conversation_id: UUID, message_id: UUID, mode: Mode
    ) -> tuple[str, History]:
        """Read only message text. Citation metadata never enters model context."""
        rows = (
            await session.execute(
                text("""
            SELECT current_message.content AS question, prior.content AS previous,
                   answer.content AS answer
            FROM agent.conversations c
            JOIN agent.messages current_message ON current_message.conversation_id=c.id
            LEFT JOIN LATERAL (
                SELECT m.id, m.content, m.sequence_number
                FROM agent.messages m
                WHERE m.conversation_id=c.id AND m.role='USER' AND m.status='COMPLETED'
                  AND m.sequence_number < current_message.sequence_number
                ORDER BY m.sequence_number DESC LIMIT 5
            ) prior ON true
            LEFT JOIN agent.executions e ON e.input_message_id=prior.id
                AND e.conversation_id=c.id AND e.status='COMPLETED'
            LEFT JOIN agent.messages answer ON answer.execution_id=e.id
                AND answer.role='ASSISTANT' AND answer.status='COMPLETED'
                AND answer.sequence_number BETWEEN prior.sequence_number+1
                                               AND current_message.sequence_number-1
            WHERE c.id=:conversation AND c.mode=:mode AND c.deleted_at IS NULL
              AND current_message.id=:message AND current_message.role='USER'
              AND current_message.status='COMPLETED' AND identity.is_active_employee()
            ORDER BY prior.sequence_number
        """),
                {"conversation": conversation_id, "message": message_id, "mode": mode},
            )
        ).all()
        if not rows:
            raise LookupError("Conversation input not found")
        return rows[0].question, tuple(
            HistoryTurn(row.previous, row.answer)
            for row in rows
            if row.previous is not None
        )

    async def history(
        self, conversation_id: UUID, *, limit: int = 50, cursor: str | None = None
    ) -> Page[Message]:
        _validate_limit(limit)
        chat = await self.get(conversation_id)
        codec = Cursor(self.key, chat.tenant_id, chat.user_id, "history", str(chat.id))
        before = int(codec.decode(cursor)) if cursor is not None else 2**63 - 1
        rows = (
            (
                await self.session.execute(
                    text(f"""
            SELECT {_FIELDS} FROM agent.messages
            WHERE conversation_id=:id AND sequence_number<:before
            ORDER BY sequence_number DESC LIMIT :count
        """),
                    dict(id=conversation_id, before=before, count=limit + 1),
                )
            )
            .mappings()
            .all()
        )
        items = tuple(Message(**row) for row in reversed(rows[:limit]))
        next_cursor = (
            codec.encode(str(items[0].sequence_number)) if len(rows) > limit else None
        )
        return Page(await self._with_citations(items), next_cursor)

    async def _with_citations(self, items: tuple[Message, ...]) -> tuple[Message, ...]:
        ids = [
            item.id
            for item in items
            if item.role == "ASSISTANT" and item.status == "COMPLETED"
        ]
        if not ids:
            return items
        rows = await self.session.execute(
            text(f"""
            SELECT c.message_id,c.citation_number,s.document_id,s.document_version_id,s.chunk_id,
                   CASE WHEN s.chunk_id IS NOT NULL THEN c.page_references END AS pages,
                   NULL::text AS gmail_message_id,NULL::text AS gmail_thread_id
            FROM agent.message_citations c
            LEFT JOIN ({_SOURCES}) s USING(document_id,document_version_id,chunk_id)
            WHERE c.message_id=ANY(CAST(:ids AS uuid[]))
            UNION ALL
            SELECT message_id,citation_number,NULL,NULL,NULL,NULL,gmail_message_id,gmail_thread_id
            FROM agent.mail_citations WHERE message_id=ANY(CAST(:ids AS uuid[]))
            ORDER BY message_id,citation_number
        """),
            dict(ids=ids),
        )
        citations: dict[UUID, list[Citation]] = defaultdict(list)
        for row in rows:
            source = (
                Source(
                    row.document_id,
                    row.document_version_id,
                    row.chunk_id,
                    tuple(row.pages),
                )
                if row.chunk_id
                else None
            )
            citations[row.message_id].append(
                Citation(
                    row.citation_number,
                    source,
                    row.gmail_message_id,
                    row.gmail_thread_id,
                )
            )
        return tuple(
            replace(item, citations=tuple(citations[item.id])) for item in items
        )
