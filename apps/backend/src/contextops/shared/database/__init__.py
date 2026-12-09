from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from contextops.shared.config import DispatcherSettings, Settings, WorkerSettings

_SET_IDENTITY = text(
    "SELECT set_config('app.tenant_id', :tenant_id, true), "
    "set_config('app.user_id', :user_id, true)"
)
_ACTIVE_IDENTITY = text("SELECT identity.is_active_employee()")


def create_database_engine(
    settings: Settings | WorkerSettings | DispatcherSettings,
) -> AsyncEngine:
    password = settings.postgres_password
    if password is None:
        raise ValueError("The database password is required")
    return create_async_engine(
        URL.create(
            "postgresql+psycopg",
            username=settings.postgres_user,
            password=password.get_secret_value(),
            host=settings.postgres_host,
            port=settings.postgres_port,
            database=settings.postgres_db,
        ),
        pool_size=settings.postgres_pool_size,
        max_overflow=settings.postgres_max_overflow,
        pool_timeout=settings.postgres_pool_timeout_seconds,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={
            "application_name": settings.postgres_user.replace("_", "-")
            if not isinstance(settings, Settings)
            else "contextops-api",
            "connect_timeout": settings.postgres_pool_timeout_seconds,
            "options": f"-c statement_timeout={settings.postgres_statement_timeout_ms}",
        },
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@dataclass(frozen=True, slots=True)
class AuthorizationContext:
    """Database identity derived from trusted authentication, never from request input."""

    tenant_id: UUID
    user_id: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, UUID) or not isinstance(self.user_id, UUID):
            raise TypeError("Authorization context requires tenant and user UUIDs")


class UnitOfWork:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @asynccontextmanager
    async def authenticated(
        self, context: AuthorizationContext
    ) -> AsyncIterator[AsyncSession]:
        if not isinstance(context, AuthorizationContext):
            raise TypeError(
                "Authenticated work requires a trusted authorization context"
            )
        async with self._sessions.begin() as session:
            await session.execute(
                _SET_IDENTITY,
                {"tenant_id": str(context.tenant_id), "user_id": str(context.user_id)},
            )
            if not await session.scalar(_ACTIVE_IDENTITY):
                raise PermissionError(
                    "Database authorization context is inactive or invalid"
                )
            yield session

    @asynccontextmanager
    async def unscoped(self) -> AsyncIterator[AsyncSession]:
        """Open an RLS-restricted transaction for pre-authentication operations."""
        async with self._sessions.begin() as session:
            yield session
