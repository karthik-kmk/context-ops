from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import DateTime, func, literal, or_, select, text, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.shared.database import AuthorizationContext, UnitOfWork

from .auth import AuthError, unauthenticated
from .domain import TEMPORARY_PASSWORD_LIFETIME, NewUser, Role, Status, User
from .employees import (
    EmployeeActor,
    EmployeeChange,
    EmployeeChangeRequest,
    EmployeeCreate,
    EmployeeFilters,
    EmployeePosition,
    check_employee_change,
    require_admin,
)
from .models import UserRow
from .postgres import PostgresPreAuthLookup, PostgresUserRepository, _user


class PostgresEmployeeStore:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list(
        self,
        actor: EmployeeActor,
        filters: EmployeeFilters,
        limit: int,
        after: EmployeePosition | None,
    ) -> list[User]:
        async with self._transaction(actor) as session:
            query = select(UserRow).where(UserRow.tenant_id == actor.context.tenant_id)
            if filters.q:
                query = query.where(
                    or_(
                        func.lower(UserRow.full_name).contains(
                            filters.q, autoescape=True
                        ),
                        UserRow.email.contains(filters.q, autoescape=True),
                    )
                )
            if filters.role is not None:
                query = query.where(UserRow.role == filters.role)
            if filters.status is not None:
                query = query.where(UserRow.status == filters.status)
            if after is not None:
                query = query.where(
                    tuple_(UserRow.created_at, UserRow.id)
                    < tuple_(
                        literal(after.created_at, DateTime(timezone=True)),
                        literal(after.user_id),
                    )
                )
            rows = await session.scalars(
                query.order_by(UserRow.created_at.desc(), UserRow.id.desc()).limit(
                    limit
                )
            )
            return [_user(row) for row in rows]

    async def get(self, actor: EmployeeActor, target: UUID) -> User:
        async with self._transaction(actor) as session:
            return await self._get(session, actor.context.tenant_id, target)

    async def create(
        self,
        actor: EmployeeActor,
        employee: EmployeeCreate,
        password_hash: str,
        correlation: UUID,
    ) -> User:
        tenant, target = actor.context.tenant_id, uuid4()
        try:
            async with self._transaction(actor, mutation=True) as session:
                now = await self._now(session)
                await PostgresUserRepository(session).add(
                    NewUser(
                        target,
                        tenant,
                        employee.email,
                        employee.full_name,
                        employee.role,
                        now + TEMPORARY_PASSWORD_LIFETIME,
                    ),
                    password_hash=password_hash,
                )
                await self._audit(
                    session, actor, target, "EMPLOYEE_CREATED", correlation
                )
                return await self._get(session, tenant, target)
        except IntegrityError as error:
            if (
                getattr(getattr(error.orig, "diag", None), "constraint_name", None)
                == "uq_users_tenant_email"
            ):
                raise AuthError(
                    409,
                    "DUPLICATE_EMAIL",
                    "An employee with this email already exists.",
                ) from None
            raise

    async def change(
        self,
        actor: EmployeeActor,
        target: UUID,
        change: EmployeeChangeRequest,
        correlation: UUID,
    ) -> User:
        tenant = actor.context.tenant_id
        async with self._transaction(actor, mutation=True) as session:
            if not await PostgresUserRepository(session).lock(tenant, target):
                raise self._not_found()
            employee = await self._get(session, tenant, target)
            admins = await session.scalar(
                select(func.count())
                .select_from(UserRow)
                .where(
                    UserRow.tenant_id == tenant,
                    UserRow.role == Role.ADMIN,
                    UserRow.status == Status.ACTIVE,
                )
            )
            check_employee_change(actor.context.user_id, employee, change, admins or 0)
            now = await self._now(session)
            statement = update(UserRow).where(
                UserRow.tenant_id == tenant, UserRow.id == target
            )
            if change.kind is EmployeeChange.ROLE:
                statement = statement.values(role=change.role)
            elif change.kind is EmployeeChange.DEACTIVATE:
                statement = statement.values(
                    status=Status.INACTIVE,
                    deactivated_at=employee.deactivated_at or now,
                )
            elif change.kind is EmployeeChange.REACTIVATE:
                statement = statement.values(status=Status.ACTIVE, deactivated_at=None)
            else:
                statement = statement.values(
                    password_hash=change.password_hash,
                    must_change_password=True,
                    temporary_password_expires_at=now + TEMPORARY_PASSWORD_LIFETIME,
                )
            await session.execute(statement.values(updated_at=now))
            if change.kind in (EmployeeChange.RESET, EmployeeChange.DEACTIVATE):
                await session.execute(
                    text("SELECT identity.revoke_employee_sessions(:target)"),
                    {"target": target},
                )
            if change.kind is EmployeeChange.DEACTIVATE:
                await session.execute(
                    text(
                        "SELECT identity.invalidate_deactivated_employee_work(:target)"
                    ),
                    {"target": target},
                )
            await self._audit(session, actor, target, change.kind, correlation)
            return await self._get(session, tenant, target)

    @asynccontextmanager
    async def _transaction(
        self,
        actor: EmployeeActor,
        *,
        mutation: bool = False,
    ) -> AsyncIterator[AsyncSession]:
        context = actor.context
        require_admin(context)
        try:
            async with self._uow.authenticated(
                AuthorizationContext(context.tenant_id, context.user_id)
            ) as session:
                if mutation:
                    if not await session.scalar(
                        text("SELECT identity.lock_employee_lifecycle()")
                    ):
                        raise AuthError(
                            403, "ADMIN_REQUIRED", "Administrator access is required."
                        )
                    if not await PostgresUserRepository(session).lock(
                        context.tenant_id, context.user_id
                    ):
                        raise unauthenticated()
                current = await PostgresPreAuthLookup(session).resolve_session(
                    actor.session_digest
                )
                if current is None or (
                    current.tenant_id,
                    current.user_id,
                    current.session_id,
                ) != (context.tenant_id, context.user_id, context.session_id):
                    raise unauthenticated()
                if current.must_change_password:
                    raise AuthError(
                        403,
                        "PASSWORD_CHANGE_REQUIRED",
                        "Change your password to continue.",
                    )
                if current.role is not Role.ADMIN:
                    raise AuthError(
                        403, "ADMIN_REQUIRED", "Administrator access is required."
                    )
                yield session
        except PermissionError:
            raise unauthenticated() from None

    async def _get(self, session: AsyncSession, tenant: UUID, target: UUID) -> User:
        user = await PostgresUserRepository(session).get(tenant, target)
        if user is None:
            raise self._not_found()
        return user

    def _not_found(self) -> AuthError:
        return AuthError(404, "EMPLOYEE_NOT_FOUND", "Employee not found.")

    async def _now(self, session: AsyncSession) -> datetime:
        return cast(datetime, await session.scalar(text("SELECT clock_timestamp()")))

    async def _audit(
        self,
        session: AsyncSession,
        actor: EmployeeActor,
        target: UUID,
        event: str,
        correlation: UUID,
    ) -> None:
        await session.execute(
            text(
                "INSERT INTO audit.events (tenant_id, actor_user_id, actor_type, event_type, "
                "resource_type, resource_id, outcome, correlation_id, metadata) "
                "VALUES (:tenant, :actor, 'USER', :event, 'employee', :target, 'SUCCESS', :correlation, '{}'::jsonb)"
            ),
            {
                "tenant": actor.context.tenant_id,
                "actor": actor.context.user_id,
                "event": event,
                "target": target,
                "correlation": correlation,
            },
        )
