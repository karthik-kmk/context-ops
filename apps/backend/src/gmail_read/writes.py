"""Version-one canonical mail content shared by proposal and private MCP boundaries."""

import hashlib
import json
import re
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .contracts import Model, Success
from .mail import EmailMessage
from .mime import Identifier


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
SCHEMAS: dict[Operation, type[Email]] = {
    "CREATE_EMAIL_DRAFT": Draft,
    "SEND_EMAIL": Send,
    "REPLY_TO_THREAD": Reply,
}


def payload_hash(
    operation: Operation, connection_id: UUID, connection_version: int, payload: object
) -> str:
    canonical = json.dumps(
        dict(
            action_type=operation,
            connection_id=str(connection_id),
            connection_version=connection_version,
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


type WriteName = Literal["create_draft", "send_email", "reply_to_thread"]
WRITES: dict[WriteName, Operation] = {
    "create_draft": "CREATE_EMAIL_DRAFT",
    "send_email": "SEND_EMAIL",
    "reply_to_thread": "REPLY_TO_THREAD",
}


class Sent(Model):
    message_id: Identifier
    thread_id: Identifier


class Created(Sent):
    draft_id: Identifier


WRITE_TOOLS: dict[
    str, tuple[type[Email], type[Success[Sent]] | type[Success[Created]]]
] = {
    "create_draft": (Draft, Success[Created]),
    "send_email": (Send, Success[Sent]),
    "reply_to_thread": (Reply, Success[Sent]),
}

MessageID = Annotated[
    str,
    Field(
        max_length=254,
        pattern=r"^<[a-zA-Z0-9_+-]+(?:\.[a-zA-Z0-9_+-]+)*@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*>$",
    ),
]


class Check(Model):
    action_type: Operation
    payload: dict[str, object]


class Match(Model):
    match: Created | Sent | None
