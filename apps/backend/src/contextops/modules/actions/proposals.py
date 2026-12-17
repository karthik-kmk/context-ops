"""Version-one email proposals and the exact handoff to the future action worker."""

import hashlib
import json
import re
from typing import Annotated, Literal, Protocol, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from contextops.modules.integrations.mail import ConnectionRef, EmailMessage
from contextops.shared.database import AuthorizationContext
from contextops.shared.llm.schemas import Tool, ToolCall
from gmail_read.mime import Identifier


def address(value: str) -> str:
    local, _, domain = value.partition("@")
    if (
        not re.fullmatch(r"[A-Za-z0-9!#$%&'*+/=?^_\x60{|}~.-]{1,64}", local)
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
    ):
        raise ValueError("Invalid address")
    if "." not in domain or any(
        not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in domain.split(".")
    ):
        raise ValueError("Invalid address")
    return local + "@" + domain.lower()


Address = Annotated[str, Field(max_length=254), AfterValidator(address)]
Recipients = Annotated[list[Address], Field(max_length=20)]
Subject = Annotated[
    str, Field(max_length=500, pattern=r"^[^\x00-\x1f\x7f\u0085\u2028\u2029]*$")
]
Body = Annotated[
    str, Field(max_length=32000, pattern=r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]*$")
]


class Email(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    to: Recipients
    cc: Recipients = Field(default_factory=list)
    subject: Subject
    body: Body

    @model_validator(mode="after")
    def valid(self) -> Self:
        recipients = self.to + self.cc + getattr(self, "bcc", [])
        if len(recipients) > 20 or len(set(x.casefold() for x in recipients)) != len(
            recipients
        ):
            raise ValueError("Duplicate or excessive recipients")
        if not isinstance(self, Draft) and (
            not recipients or not self.subject.strip() or not self.body.strip()
        ):
            raise ValueError("Incomplete email")
        return self


class Send(Email):
    bcc: Recipients = Field(default_factory=list)


class Draft(Send):
    to: Recipients = Field(default_factory=list)
    subject: Subject = ""
    body: Body = ""
    thread_id: Identifier | None = None
    reply_to_message_id: Identifier | None = None

    @model_validator(mode="after")
    def paired(self) -> Self:
        if bool(self.thread_id) != bool(self.reply_to_message_id):
            raise ValueError("Incomplete reference")
        return self


class Reply(Email):
    thread_id: Identifier
    reply_to_message_id: Identifier


type Operation = Literal["CREATE_EMAIL_DRAFT", "SEND_EMAIL", "REPLY_TO_THREAD"]
OPERATIONS: dict[str, Operation] = {
    "propose_email_draft": "CREATE_EMAIL_DRAFT",
    "propose_send_email": "SEND_EMAIL",
    "propose_reply": "REPLY_TO_THREAD",
}
SCHEMAS: dict[Operation, type[Email]] = {
    "CREATE_EMAIL_DRAFT": Draft,
    "SEND_EMAIL": Send,
    "REPLY_TO_THREAD": Reply,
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
    canonical = json.dumps(
        dict(
            action_type=operation,
            connection_id=str(connection.id),
            connection_version=connection.version,
            payload_schema_version=1,
            payload=payload,
        ),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_reference(email: Draft | Reply, message: EmailMessage) -> None:
    if (email.thread_id, email.reply_to_message_id, email.subject) != (
        message.thread_id,
        message.id,
        message.subject,
    ):
        raise ValueError("Reply reference mismatch")
    visible = (*message.recipients.to, *message.recipients.cc)
    if message.sender:
        visible = (*visible, message.sender)
    participants = {person.email.casefold() for person in visible}
    if any(
        recipient.casefold() not in participants
        for recipient in email.to + email.cc + getattr(email, "bcc", [])
    ):
        raise ValueError("Unexpected recipient")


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
