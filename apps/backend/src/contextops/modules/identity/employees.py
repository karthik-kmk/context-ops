from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from anyio import CapacityLimiter, to_thread

from .auth import AuthContext, AuthError
from .domain import Role, Status, User
from .password_policy import generate_temporary_password
from .ports import PasswordHashing


@dataclass(frozen=True, slots=True)
class EmployeeActor:
    context: AuthContext
    session_digest: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class EmployeeFilters:
    q: str = ""
    role: Role | None = None
    status: Status | None = None


@dataclass(frozen=True, slots=True)
class EmployeePosition:
    created_at: datetime
    user_id: UUID


@dataclass(frozen=True, slots=True)
class EmployeeCreate:
    email: str
    full_name: str
    role: Role

    @classmethod
    def from_input(cls, email: str, full_name: str, role: Role) -> "EmployeeCreate":
        email, full_name = email.strip().lower(), full_name.strip()
        local, separator, host = email.partition("@")
        if (
            not (local and separator and host)
            or "@" in host
            or len(email) > 254
            or any(char.isspace() for char in email)
            or "\0" in email
            or not 1 <= len(full_name) <= 150
            or "\0" in full_name
        ):
            raise AuthError(
                422, "VALIDATION_ERROR", "Enter a valid employee name and email."
            )
        return cls(email, full_name, role)


class EmployeeChange(StrEnum):
    ROLE = "EMPLOYEE_ROLE_CHANGED"
    DEACTIVATE = "EMPLOYEE_DEACTIVATED"
    REACTIVATE = "EMPLOYEE_REACTIVATED"
    RESET = "EMPLOYEE_PASSWORD_RESET"


@dataclass(frozen=True, slots=True)
class EmployeeChangeRequest:
    kind: EmployeeChange
    role: Role | None = None
    password_hash: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class TemporaryPassword:
    employee: User
    password: str = field(repr=False)


class EmployeeStore(Protocol):
    async def list(
        self,
        actor: EmployeeActor,
        filters: EmployeeFilters,
        limit: int,
        after: EmployeePosition | None,
    ) -> list[User]: ...
    async def get(self, actor: EmployeeActor, target: UUID) -> User: ...
    async def create(
        self,
        actor: EmployeeActor,
        employee: EmployeeCreate,
        password_hash: str,
        correlation: UUID,
    ) -> User: ...
    async def change(
        self,
        actor: EmployeeActor,
        target: UUID,
        change: EmployeeChangeRequest,
        correlation: UUID,
    ) -> User: ...


def require_admin(context: AuthContext) -> None:
    context.require_password_changed()
    if context.role is not Role.ADMIN:
        raise AuthError(403, "ADMIN_REQUIRED", "Administrator access is required.")


def check_employee_change(
    actor_id: UUID,
    target: User,
    change: EmployeeChangeRequest,
    active_admins: int,
) -> None:
    removes_admin = (
        target.role is Role.ADMIN
        and target.status is Status.ACTIVE
        and (
            change.kind is EmployeeChange.DEACTIVATE
            or (change.kind is EmployeeChange.ROLE and change.role is Role.EMPLOYEE)
        )
    )
    if removes_admin and active_admins <= 1:
        raise AuthError(
            409, "LAST_ACTIVE_ADMIN", "At least one active administrator is required."
        )
    if actor_id == target.id and (removes_admin or change.kind is EmployeeChange.RESET):
        raise AuthError(
            403,
            "SELF_MANAGEMENT_FORBIDDEN",
            "This operation requires another administrator.",
        )


class EmployeeManagement:
    def __init__(self, store: EmployeeStore, hasher: PasswordHashing) -> None:
        self.store = store
        self._hasher = hasher
        self._hash_workers = CapacityLimiter(2)

    async def create(
        self,
        actor: EmployeeActor,
        employee: EmployeeCreate,
        correlation: UUID,
    ) -> TemporaryPassword:
        require_admin(actor.context)
        password = generate_temporary_password()
        encoded = await self._hash(password)
        user = await self.store.create(actor, employee, encoded, correlation)
        return TemporaryPassword(user, password)

    async def reset(
        self,
        actor: EmployeeActor,
        target: UUID,
        correlation: UUID,
    ) -> TemporaryPassword:
        require_admin(actor.context)
        if actor.context.user_id == target:
            raise AuthError(
                403,
                "SELF_MANAGEMENT_FORBIDDEN",
                "Use the self-service password change endpoint.",
            )
        password = generate_temporary_password()
        encoded = await self._hash(password)
        user = await self.store.change(
            actor,
            target,
            EmployeeChangeRequest(EmployeeChange.RESET, password_hash=encoded),
            correlation,
        )
        return TemporaryPassword(user, password)

    async def _hash(self, value: str) -> str:
        return await to_thread.run_sync(
            self._hasher.hash, value, limiter=self._hash_workers
        )
