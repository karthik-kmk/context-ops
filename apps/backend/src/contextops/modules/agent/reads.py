"""Read-only agent tools. No model-controlled owner, connection, cursor or grant."""

import asyncio
from dataclasses import dataclass
from uuid import uuid5

from pydantic import Field

from contextops.modules.integrations.mail import EmailMessage, Summary
from contextops.modules.integrations.mcp_client import MailClient
from contextops.modules.retrieval.domain import HybridQuery, RetrievalQuery
from contextops.modules.retrieval.hybrid import EvidenceRevalidator
from contextops.modules.retrieval.search import KnowledgeSearch
from contextops.shared.database import AuthorizationContext
from contextops.shared.llm.schemas import Tool, ToolCall
from gmail_read.contracts import Get, Model
from gmail_read.mime import Identifier

from .orchestration import (
    AgentState,
    DocumentSource,
    Evidence,
    MailSource,
    ReadCall,
    ReadResult,
)


class Query(Model):
    query: str = Field(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f\x7f]+$")


class ThreadId(Model):
    thread_id: Identifier


_SCHEMAS: dict[str, tuple[type[Model], str]] = {
    "search_knowledge": (Query, "Search authorized documents"),
    "search_emails": (Query, "Search Gmail summaries"),
    "get_email": (Get, "Read one Gmail message"),
    "get_email_thread": (ThreadId, "Read a Gmail thread"),
}


def tools() -> tuple[Tool, ...]:
    return tuple(
        Tool(name=name, description=description, parameters=schema.model_json_schema())
        for name, (schema, description) in _SCHEMAS.items()
    )


def normalize(calls: tuple[ToolCall, ...], state: AgentState) -> tuple[ReadCall, ...]:
    seen = {item.id for item in state.tool_results}
    batch = []
    for offset, call in enumerate(calls, 1):
        if call.name not in _SCHEMAS:
            raise ValueError
        parsed = _SCHEMAS[call.name][0].model_validate(call.arguments, strict=True)
        value = next(iter(parsed.model_dump().values()))
        key = call.id if call.id is not None else f"read-{state.reads + offset}"
        if key in seen or not value.strip():
            raise ValueError
        seen.add(key)
        batch.append(ReadCall.model_validate(dict(id=key, name=call.name, value=value)))
    return tuple(batch)


def _mail(item: Summary, state: AgentState) -> Evidence:
    body = item.body_text if isinstance(item, EmailMessage) else item.snippet
    sender = item.sender.email if item.sender else ""
    content = f"From: {sender}\nDate: {item.received_at.isoformat()}\nSubject: {item.subject}\n{body}"
    return Evidence(
        id=f"ev-{uuid5(state.execution, 'mail:' + item.id)}",
        source=MailSource(message_id=item.id, thread_id=item.thread_id),
        excerpt=content[:1500],
        truncated=len(content) > 1500
        or not isinstance(item, EmailMessage)
        or item.body_truncated,
    )


@dataclass(frozen=True)
class AgentReads:
    search: KnowledgeSearch
    revalidator: EvidenceRevalidator
    mail: MailClient | None

    async def verify(self, owner: AuthorizationContext, state: AgentState) -> None:
        sources = [
            item.source
            for result in state.tool_results
            for item in result.items
            if isinstance(item.source, DocumentSource)
        ]
        if sources:
            current = await self.revalidator.current(
                RetrievalQuery(state.question.strip()[:2000]),
                owner,
                tuple(dict.fromkeys(s.chunk_id for s in sources)),
            )
            for source in sources:
                chunk = current.get(source.chunk_id)
                if not chunk or (chunk.document_id, chunk.version_id) != (
                    source.document_id,
                    source.version_id,
                ):
                    raise PermissionError

    async def read(
        self, owner: AuthorizationContext, state: AgentState, call: ReadCall
    ) -> ReadResult:
        try:
            async with asyncio.timeout(30):
                return await self._execute(owner, state, call)
        except PermissionError:
            raise PermissionError("Read denied") from None
        except Exception:
            return ReadResult(id=call.id, name=call.name, status="unavailable")

    async def _execute(
        self, owner: AuthorizationContext, state: AgentState, call: ReadCall
    ) -> ReadResult:
        more = False
        if call.name == "search_knowledge":
            result = await self.search.execute(HybridQuery(call.value), owner, top_k=4)
            items = tuple(
                Evidence(
                    id=item.evidence_id,
                    source=DocumentSource(
                        chunk_id=item.chunk.chunk_id,
                        document_id=item.chunk.document_id,
                        version_id=item.chunk.version_id,
                    ),
                    excerpt=item.chunk.content[:2100],
                    truncated=len(item.chunk.content) > 2100,
                )
                for item in result.items
            )
        elif state.connection is None or self.mail is None:
            return ReadResult(id=call.id, name=call.name, status="unavailable")
        else:
            gateway = self.mail.for_execution(owner, state.execution)
            messages: tuple[Summary, ...]
            if call.name == "search_emails":
                page = await gateway.list_messages(
                    owner, query=call.value, limit=5, expected=state.connection
                )
                messages = page.items
                more = bool(page.next_cursor)
            elif call.name == "get_email":
                messages = (
                    await gateway.get_message(
                        owner, call.value, expected=state.connection
                    ),
                )
            else:
                thread = await gateway.get_thread(
                    owner, call.value, limit=5, expected=state.connection
                )
                messages = thread.messages
                more = thread.truncated or bool(thread.next_cursor)
            items = tuple(_mail(message, state) for message in messages)
        return ReadResult(
            id=call.id,
            name=call.name,
            status="truncated" if more else "ok" if items else "empty",
            items=items,
        )
