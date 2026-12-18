from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .proposals import Operation

type Status = Literal[
    "PROPOSED",
    "AWAITING_APPROVAL",
    "APPROVED",
    "EXECUTING",
    "SUCCEEDED",
    "FAILED",
    "UNCERTAIN",
    "REJECTED",
    "EXPIRED",
    "CANCELLED",
]
type Origin = Literal["MANUAL", "AGENT"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Compose(Input):
    action_type: Operation
    payload: dict[str, object]


class Edit(Input):
    expected_version_id: UUID
    payload: dict[str, object]


class Decision(Input):
    version_id: UUID
    payload_hash: str = Field(pattern="^[0-9a-f]{64}$")


class Filters(Input):
    status: Status | None = None
    action_type: Operation | None = None
    origin: Origin | None = None
    execution_id: UUID | None = None
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = None


class Version(BaseModel):
    id: UUID
    version_number: int
    payload_hash: str
    payload: dict[str, object]
    citations: list[dict[str, object]] = Field(default_factory=list)


class Approval(BaseModel):
    id: UUID
    version_id: UUID
    decision: Literal["APPROVED", "REJECTED"]
    decided_at: datetime
    valid_until: datetime


class Accepted(BaseModel):
    action_id: UUID
    approval_id: UUID
    status: Status
    approved_version_id: UUID
    approved_at: datetime


class Outcome(BaseModel):
    provider_message_id: str | None
    provider_thread_id: str | None
    provider_draft_id: str | None
    error_code: str | None
    completed_at: datetime | None


class ActionResponse(BaseModel):
    id: UUID
    action_type: Operation
    origin: Origin
    status: Status
    execution_id: UUID | None
    provider: Literal["GMAIL"]
    sender_email: str | None
    current_version: Version
    approval: Approval | None
    outcome: Outcome | None
    created_at: datetime
    expires_at: datetime
    completed_at: datetime | None


class Page(BaseModel):
    items: list[ActionResponse]
    next_cursor: str | None
    has_more: bool
