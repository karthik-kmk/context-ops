"""Internal agent execution contract. Only the worker supplies identity and elapsed time."""

from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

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


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: UUID
    role: Literal["user", "assistant"]
    content: Text


class AgentState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    execution: UUID
    conversation: UUID
    question: Text
    history: tuple[Turn, ...] = Field(default=(), max_length=16)
    evidence: tuple[Text, ...] = Field(default=(), max_length=12)
    tool_results: tuple[Text, ...] = Field(default=(), max_length=MAX_READS)
    proposal_id: UUID | None = None
    approval: Literal["approved", "rejected", "expired"] | None = None
    outcome: Literal["accepted", "failed", "uncertain"] | None = None
    iterations: int = Field(default=0, ge=0, le=MAX_ITERATIONS)
    reads: int = Field(default=0, ge=0, le=MAX_READS)
    final: Text | None = None
    error: Failure | None = None

    def can_read(self, batch: int) -> bool:
        return 0 < batch <= MAX_PARALLEL and self.reads + batch <= MAX_READS

    def can_propose(self) -> bool:
        return int(self.proposal_id is not None) < MAX_PROPOSALS


class AgentOrchestratorPort(Protocol):
    async def run(self, owner: AuthorizationContext, execution: UUID) -> AgentState: ...
