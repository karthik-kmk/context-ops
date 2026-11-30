from dataclasses import dataclass
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .auth import AuthContext, AuthError, session_digest, unauthenticated
from .auth_api import (
    SESSION_COOKIE,
    AuthRoute,
    UserResponse,
    correlation_id,
    require_auth,
    require_csrf_header,
)
from .auth_security import ValkeyEmployeeLimiter
from .domain import Role, Status
from .employee_cursor import EmployeeCursor
from .employees import (
    EmployeeActor,
    EmployeeChange,
    EmployeeChangeRequest,
    EmployeeCreate,
    EmployeeFilters,
    EmployeeManagement,
    EmployeePosition,
    TemporaryPassword,
    require_admin,
)


class EmployeeCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[str, Field(min_length=1, max_length=254)]
    full_name: Annotated[str, Field(min_length=1, max_length=150)]
    role: Role = Role.EMPLOYEE


class EmployeeRoleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


class EmployeePage(BaseModel):
    items: list[UserResponse]
    next_cursor: str | None
    has_more: bool


class TemporaryPasswordResponse(BaseModel):
    employee: UserResponse
    temporary_password: str = Field(repr=False)
    expires_at: datetime

    @classmethod
    def from_result(cls, result: TemporaryPassword) -> "TemporaryPasswordResponse":
        expires_at = result.employee.temporary_password_expires_at
        if expires_at is None:
            raise RuntimeError("Temporary password expiry is missing")
        return cls(
            employee=UserResponse.from_user(result.employee),
            temporary_password=result.password,
            expires_at=expires_at,
        )


@dataclass(frozen=True, slots=True)
class EmployeeHttp:
    service: EmployeeManagement
    cursor: EmployeeCursor
    limiter: ValkeyEmployeeLimiter


def employee_http(request: Request) -> EmployeeHttp:
    employee: EmployeeHttp | None = request.state.employee_http
    if employee is None:
        raise AuthError(
            503,
            "EMPLOYEE_UNAVAILABLE",
            "Employee management is temporarily unavailable.",
        )
    return employee


EmployeeHttpDep = Annotated[EmployeeHttp, Depends(employee_http)]


async def employee_actor(
    request: Request,
    context: Annotated[AuthContext, Depends(require_auth)],
    employees: EmployeeHttpDep,
) -> EmployeeActor:
    require_admin(context)
    digest = session_digest(request.cookies.get(SESSION_COOKIE))
    if digest is None:
        raise unauthenticated()
    await employees.limiter.check(context.tenant_id, context.user_id)
    return EmployeeActor(context, digest)


Actor = Annotated[EmployeeActor, Depends(employee_actor)]
router = APIRouter(
    prefix="/api/v1/employees", tags=["employees"], route_class=AuthRoute
)
mutation = [Depends(require_csrf_header)]


@router.post("", status_code=201, dependencies=mutation)
async def create_employee(
    body: EmployeeCreateBody,
    actor: Actor,
    employees: EmployeeHttpDep,
) -> TemporaryPasswordResponse:
    employee = EmployeeCreate.from_input(body.email, body.full_name, body.role)
    result = await employees.service.create(actor, employee, correlation_id())
    return TemporaryPasswordResponse.from_result(result)


@router.get("")
async def list_employees(
    actor: Actor,
    employees: EmployeeHttpDep,
    q: Annotated[str, Query(max_length=254, pattern=r"^[^\x00]*$")] = "",
    role: Role | None = None,
    status: Status | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: str | None = None,
) -> EmployeePage:
    filters = EmployeeFilters(q.strip().lower(), role, status)
    after = (
        employees.cursor.decode(actor.context, filters, cursor)
        if cursor is not None
        else None
    )
    rows = await employees.service.store.list(actor, filters, limit + 1, after)
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = employees.cursor.encode(
            actor.context, filters, EmployeePosition(last.created_at, last.id)
        )
    return EmployeePage(
        items=[UserResponse.from_user(row) for row in rows[:limit]],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
    )


@router.get("/{employee_id}")
async def get_employee(
    employee_id: UUID, actor: Actor, employees: EmployeeHttpDep
) -> UserResponse:
    return UserResponse.from_user(await employees.service.store.get(actor, employee_id))


@router.patch("/{employee_id}/role", dependencies=mutation)
async def change_role(
    employee_id: UUID,
    body: EmployeeRoleBody,
    actor: Actor,
    employees: EmployeeHttpDep,
) -> UserResponse:
    return await _change(
        actor,
        employees,
        employee_id,
        EmployeeChangeRequest(EmployeeChange.ROLE, body.role),
    )


@router.post("/{employee_id}/deactivate", dependencies=mutation)
async def deactivate(
    employee_id: UUID, actor: Actor, employees: EmployeeHttpDep
) -> UserResponse:
    return await _change(
        actor, employees, employee_id, EmployeeChangeRequest(EmployeeChange.DEACTIVATE)
    )


@router.post("/{employee_id}/reactivate", dependencies=mutation)
async def reactivate(
    employee_id: UUID, actor: Actor, employees: EmployeeHttpDep
) -> UserResponse:
    return await _change(
        actor, employees, employee_id, EmployeeChangeRequest(EmployeeChange.REACTIVATE)
    )


@router.post("/{employee_id}/reset-password", dependencies=mutation)
async def reset_password(
    employee_id: UUID,
    actor: Actor,
    employees: EmployeeHttpDep,
) -> TemporaryPasswordResponse:
    result = await employees.service.reset(actor, employee_id, correlation_id())
    return TemporaryPasswordResponse.from_result(result)


async def _change(
    actor: EmployeeActor,
    employees: EmployeeHttpDep,
    employee_id: UUID,
    change: EmployeeChangeRequest,
) -> UserResponse:
    return UserResponse.from_user(
        await employees.service.store.change(
            actor, employee_id, change, correlation_id()
        )
    )
