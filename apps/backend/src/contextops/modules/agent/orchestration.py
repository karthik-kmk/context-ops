"""Internal agent execution contract. Only the worker supplies identity and elapsed time."""

from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from contextops.modules.actions.proposals import Binding, DispatchRequest, Intent
from contextops.modules.integrations.mail import ConnectionRef
from contextops.modules.retrieval.prompt import AnswerStatus
from contextops.shared.database import AuthorizationContext

MAX_ITERATIONS = 6
MAX_READS = 10
MAX_PARALLEL = 3
MAX_PROPOSALS = 1
ACTIVE_SECONDS = 180
LLM_SECONDS = 90

type Text = Annotated[str, Field(min_length=1, max_length=8000)]
type Failure = Literal[
    "cancelled", "deadline", "limit", "generation_failed", "unsupported"
]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ReadCall(Record):
    id: str = Field(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")
    name: Literal["search_knowledge", "search_emails", "get_email", "get_email_thread"]
    value: str = Field(min_length=1, max_length=512)


class DocumentSource(Record):
    chunk_id: UUID
    document_id: UUID
    version_id: UUID


class MailSource(Record):
    message_id: str = Field(max_length=512)
    thread_id: str = Field(max_length=512)


type Source = DocumentSource | MailSource


class Evidence(Record):
    id: str = Field(max_length=48)
    source: Source
    excerpt: Text
    truncated: bool


class ReadResult(Record):
    id: str = Field(max_length=128)
    name: str = Field(max_length=32)
    status: Literal["ok", "empty", "unavailable", "truncated"]
    items: tuple[Evidence, ...] = Field(default=(), max_length=5)


class FinalAnswer(Record):
    answer_status: AnswerStatus
    answer: Text
    citations: tuple[Source, ...] = Field(max_length=50)
    unavailable: tuple[str, ...] = Field(max_length=MAX_READS)


class AgentState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    execution: UUID
    conversation: UUID
    question: Text
    history: tuple[Text, ...] = Field(default=(), max_length=5)
    connection: ConnectionRef | None = None
    pending: tuple[ReadCall, ...] = Field(default=(), max_length=MAX_READS)
    llm_seconds: float = Field(default=0, ge=0, le=LLM_SECONDS, allow_inf_nan=False)
    started: float | None = None
    tool_results: tuple[ReadResult, ...] = Field(default=(), max_length=MAX_READS)
    intent: Intent | None = None
    binding: Binding | None = None
    waiting: bool = False
    dispatch: DispatchRequest | None = None
    proposal_id: UUID | None = None
    approval: Literal["approved", "rejected", "expired"] | None = None
    outcome: Literal["accepted", "failed", "uncertain"] | None = None
    iterations: int = Field(default=0, ge=0, le=MAX_ITERATIONS)
    reads: int = Field(default=0, ge=0, le=MAX_READS)
    final: FinalAnswer | None = None
    error: Failure | None = None

    def can_read(self, batch: int) -> bool:
        return 0 < batch <= MAX_PARALLEL and self.reads + batch <= MAX_READS

    def can_propose(self) -> bool:
        return (
            self.intent is None
            and self.binding is None
            and int(self.proposal_id is not None) < MAX_PROPOSALS
        )


class AgentOrchestratorPort(Protocol):
    async def run(self, owner: AuthorizationContext, execution: UUID) -> AgentState: ...
