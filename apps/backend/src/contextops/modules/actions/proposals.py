"""Version-one email proposals and the exact handoff to the future action worker."""

from typing import Literal, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from contextops.modules.integrations.mail import ConnectionRef
from contextops.shared.database import AuthorizationContext
from contextops.shared.llm.schemas import Tool, ToolCall
from gmail_read.writes import SCHEMAS as SCHEMAS
from gmail_read.writes import Draft as Draft
from gmail_read.writes import Email
from gmail_read.writes import Operation as Operation
from gmail_read.writes import Reply as Reply
from gmail_read.writes import payload_hash as canonical_hash
from gmail_read.writes import verify_reference as verify_reference

OPERATIONS: dict[str, Operation] = {
    "propose_email_draft": "CREATE_EMAIL_DRAFT",
    "propose_send_email": "SEND_EMAIL",
    "propose_reply": "REPLY_TO_THREAD",
}


def proposal_tools() -> tuple[Tool, ...]:
    return tuple(
        Tool(
            name=name,
            description="Propose for employee review only. No external write.",
            parameters=SCHEMAS[op].model_json_schema(),
        )
        for name, op in OPERATIONS.items()
    )


class Binding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    action_id: UUID
    version_id: UUID
    payload_hash: str = Field(pattern="^[0-9a-f]{64}$")


class DispatchRequest(Binding):
    approval_id: UUID
    execution_id: UUID
    connection: ConnectionRef


class Intent(BaseModel):
    """Only validated, normalized content crosses the pre-persistence checkpoint."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    operation: Operation
    content: str = Field(max_length=220000, repr=False)

    @classmethod
    def parse(cls, call: ToolCall) -> Self:
        if call.name not in OPERATIONS:
            raise ValueError("Unknown proposal tool")
        op = OPERATIONS[call.name]
        email = SCHEMAS[op].model_validate(call.arguments, strict=True)
        return cls(operation=op, content=email.model_dump_json(exclude_none=True))

    def email(self) -> Email:
        return SCHEMAS[self.operation].model_validate_json(self.content, strict=True)

    def digest(self, connection: ConnectionRef) -> str:
        return payload_hash(
            self.operation, connection, self.email().model_dump(exclude_none=True)
        )


def payload_hash(
    operation: Operation, connection: ConnectionRef, payload: object
) -> str:
    return canonical_hash(operation, connection.id, connection.version, payload)


type Decision = DispatchRequest | Literal["rejected"] | None


class ProposalPort(Protocol):
    async def propose(
        self,
        owner: AuthorizationContext,
        execution: UUID,
        connection: ConnectionRef,
        intent: Intent,
        active_ms: int,
    ) -> Binding: ...
    async def decision(
        self,
        owner: AuthorizationContext,
        execution: UUID,
        connection: ConnectionRef,
        binding: Binding,
    ) -> Decision: ...
