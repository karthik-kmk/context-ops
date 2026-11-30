from datetime import datetime
from uuid import UUID

from sqlalchemy import insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from .domain import (
    SESSION_IDLE_TIMEOUT,
    SESSION_TOUCH_INTERVAL,
    LoginUser,
    NewUser,
    ResolvedSession,
    Role,
    Session,
    Status,
    Tenant,
    User,
)
from .models import SessionRow, TenantRow, UserRow


def _user(row: UserRow) -> User:
    return User(
        id=row.id,
        tenant_id=row.tenant_id,
        email=row.email,
        full_name=row.full_name,
        role=Role(row.role),
        status=Status(row.status),
        must_change_password=row.must_change_password,
        temporary_password_expires_at=row.temporary_password_expires_at,
        password_changed_at=row.password_changed_at,
        last_login_at=row.last_login_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        deactivated_at=row.deactivated_at,
    )


class PostgresTenantRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, tenant_id: UUID) -> Tenant | None:
        row = await self._session.scalar(
            select(TenantRow).where(TenantRow.id == tenant_id)
        )
        if row is None:
            return None
        return Tenant(
            row.id,
            row.name,
            row.slug,
            Status(row.status),
            row.created_at,
            row.updated_at,
        )


class PostgresUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, tenant_id: UUID, user_id: UUID) -> User | None:
        row = await self._session.scalar(
            select(UserRow).where(UserRow.tenant_id == tenant_id, UserRow.id == user_id)
        )
        return _user(row) if row is not None else None

    async def add(self, user: NewUser, *, password_hash: str) -> None:
        await self._session.execute(
            insert(UserRow)
            .values(
                id=user.id,
                tenant_id=user.tenant_id,
                email=user.email,
                full_name=user.full_name,
                role=user.role,
                password_hash=password_hash,
                temporary_password_expires_at=user.temporary_password_expires_at,
            )
            .inline()
        )

    async def lock(self, tenant_id: UUID, user_id: UUID) -> bool:
        return (
            await self._session.scalar(
                select(UserRow.id)
                .where(UserRow.tenant_id == tenant_id, UserRow.id == user_id)
                .with_for_update()
            )
            is not None
        )

    async def record_login(
        self,
        tenant_id: UUID,
        user_id: UUID,
        now: datetime,
        replacement_hash: str | None,
    ) -> None:
        statement = (
            update(UserRow)
            .where(
                UserRow.tenant_id == tenant_id,
                UserRow.id == user_id,
            )
            .values(last_login_at=now, updated_at=now)
        )
        if replacement_hash is not None:
            statement = statement.values(password_hash=replacement_hash)
        await self._session.execute(statement)

    async def replace_password(
        self, tenant_id: UUID, user_id: UUID, password_hash: str, now: datetime
    ) -> None:
        await self._session.execute(
            update(UserRow)
            .where(UserRow.tenant_id == tenant_id, UserRow.id == user_id)
            .values(
                password_hash=password_hash,
                must_change_password=False,
                temporary_password_expires_at=None,
                password_changed_at=now,
                updated_at=now,
            )
        )


class PostgresSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(
        self, tenant_id: UUID, user_id: UUID, session_id: UUID
    ) -> Session | None:
        row = await self._session.scalar(
            select(SessionRow).where(
                SessionRow.tenant_id == tenant_id,
                SessionRow.user_id == user_id,
                SessionRow.id == session_id,
            )
        )
        if row is None:
            return None
        return Session(
            row.id,
            row.tenant_id,
            row.user_id,
            row.created_at,
            row.last_seen_at,
            row.expires_at,
            row.revoked_at,
            row.revocation_reason,
        )

    async def add(self, session: Session, *, token_hash: bytes) -> None:
        await self._session.execute(
            insert(SessionRow)
            .values(
                id=session.id,
                tenant_id=session.tenant_id,
                user_id=session.user_id,
                token_hash=token_hash,
                created_at=session.created_at,
                last_seen_at=session.last_seen_at,
                expires_at=session.expires_at,
                revoked_at=session.revoked_at,
                revocation_reason=session.revocation_reason,
            )
            .inline()
        )

    async def touch(
        self, tenant_id: UUID, user_id: UUID, session_id: UUID, *, now: datetime
    ) -> bool:
        result = await self._session.scalars(
            update(SessionRow)
            .where(
                SessionRow.tenant_id == tenant_id,
                SessionRow.user_id == user_id,
                SessionRow.id == session_id,
                SessionRow.revoked_at.is_(None),
                SessionRow.expires_at > now,
                SessionRow.last_seen_at > now - SESSION_IDLE_TIMEOUT,
                SessionRow.last_seen_at <= now - SESSION_TOUCH_INTERVAL,
            )
            .values(last_seen_at=now)
            .returning(SessionRow.id)
        )
        return result.one_or_none() is not None

    async def revoke(
        self,
        tenant_id: UUID,
        user_id: UUID,
        session_id: UUID,
        *,
        now: datetime,
        reason: str,
    ) -> bool:
        return bool(await self._revoke(tenant_id, user_id, now, reason, session_id))

    async def revoke_all(
        self, tenant_id: UUID, user_id: UUID, *, now: datetime, reason: str
    ) -> int:
        return await self._revoke(tenant_id, user_id, now, reason)

    async def _revoke(
        self,
        tenant_id: UUID,
        user_id: UUID,
        now: datetime,
        reason: str,
        session_id: UUID | None = None,
    ) -> int:
        statement = update(SessionRow).where(
            SessionRow.tenant_id == tenant_id,
            SessionRow.user_id == user_id,
            SessionRow.revoked_at.is_(None),
            SessionRow.created_at <= now,
        )
        if session_id is not None:
            statement = statement.where(SessionRow.id == session_id)
        result = await self._session.scalars(
            statement.values(revoked_at=now, revocation_reason=reason).returning(
                SessionRow.id
            )
        )
        return len(result.all())


class PostgresPreAuthLookup:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lookup_login_user(self, tenant_slug: str, email: str) -> LoginUser | None:
        result = await self._session.execute(
            text("SELECT * FROM identity.lookup_login_user(:tenant_slug, :email)"),
            {"tenant_slug": tenant_slug, "email": email},
        )
        row = result.one_or_none()
        if row is None:
            return None
        return LoginUser(
            row.tenant_id,
            row.user_id,
            Role(row.role),
            row.password_hash,
            row.must_change_password,
            row.temporary_password_expires_at,
        )

    async def resolve_session(self, token_hash: bytes) -> ResolvedSession | None:
        result = await self._session.execute(
            text("SELECT * FROM identity.resolve_session(:token_hash)"),
            {"token_hash": token_hash},
        )
        row = result.one_or_none()
        if row is None:
            return None
        return ResolvedSession(
            row.session_id,
            row.tenant_id,
            row.user_id,
            Role(row.role),
            row.must_change_password,
            row.expires_at,
            row.last_seen_at,
        )
