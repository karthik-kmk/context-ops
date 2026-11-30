from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

SESSION_LIFETIME = timedelta(hours=24)
SESSION_IDLE_TIMEOUT = timedelta(hours=2)
SESSION_TOUCH_INTERVAL = timedelta(minutes=5)
TEMPORARY_PASSWORD_LIFETIME = timedelta(hours=24)


class Status(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class Role(StrEnum):
    ADMIN = "ADMIN"
    EMPLOYEE = "EMPLOYEE"


@dataclass(frozen=True, slots=True)
class Tenant:
    id: UUID
    name: str
    slug: str
    status: Status
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class User:
    id: UUID
    tenant_id: UUID
    email: str
    full_name: str
    role: Role
    status: Status
    must_change_password: bool
    temporary_password_expires_at: datetime | None
    password_changed_at: datetime | None
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime
    deactivated_at: datetime | None


@dataclass(frozen=True, slots=True)
class NewUser:
    id: UUID
    tenant_id: UUID
    email: str
    full_name: str
    role: Role = Role.EMPLOYEE
    temporary_password_expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Session:
    id: UUID
    tenant_id: UUID
    user_id: UUID
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    revocation_reason: str | None = None

    def is_valid_at(self, now: datetime) -> bool:
        return (
            self.revoked_at is None
            and self.last_seen_at <= now < self.expires_at
            and now - self.last_seen_at < SESSION_IDLE_TIMEOUT
        )

    def should_touch_at(self, now: datetime) -> bool:
        return (
            self.is_valid_at(now) and now - self.last_seen_at >= SESSION_TOUCH_INTERVAL
        )


@dataclass(frozen=True, slots=True)
class LoginUser:
    tenant_id: UUID
    user_id: UUID
    role: Role
    password_hash: str = field(repr=False)
    must_change_password: bool
    temporary_password_expires_at: datetime | None

    def temporary_password_expired_at(self, now: datetime) -> bool:
        return (
            self.must_change_password
            and self.temporary_password_expires_at is not None
            and now >= self.temporary_password_expires_at
        )


@dataclass(frozen=True, slots=True)
class ResolvedSession:
    session_id: UUID
    tenant_id: UUID
    user_id: UUID
    role: Role
    must_change_password: bool
    expires_at: datetime
    last_seen_at: datetime
