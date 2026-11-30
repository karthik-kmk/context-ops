from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.shared.database import AuthorizationContext, UnitOfWork

from .auth import (
    AuthContext,
    AuthError,
    AuthProfile,
    invalid_credentials,
    unauthenticated,
)
from .domain import (
    SESSION_LIFETIME,
    SESSION_TOUCH_INTERVAL,
    LoginUser,
    ResolvedSession,
    Session,
    Tenant,
)
from .postgres import (
    PostgresPreAuthLookup,
    PostgresSessionRepository,
    PostgresTenantRepository,
    PostgresUserRepository,
)


class PostgresAuthStore:
    def __init__(self, uow: UnitOfWork, tenant_slug: str) -> None:
        self._uow = uow
        self._tenant_slug = tenant_slug

    async def lookup(self, email: str) -> LoginUser | None:
        async with self._uow.unscoped() as session:
            return await self._lookup(session, email)

    async def issue(
        self,
        email: str,
        verified: LoginUser,
        digest: bytes,
        correlation_id: UUID,
        replacement_hash: str | None,
    ) -> AuthProfile:
        tenant_id, user_id = verified.tenant_id, verified.user_id
        try:
            async with self._uow.authenticated(
                AuthorizationContext(tenant_id, user_id)
            ) as session:
                users = PostgresUserRepository(session)
                if not await users.lock(tenant_id, user_id):
                    raise invalid_credentials()
                latest = await self._lookup(session, email)
                if latest is None or latest != verified:
                    raise invalid_credentials()
                now = await self._now(session)
                if latest.temporary_password_expired_at(now):
                    raise AuthError(
                        403,
                        "TEMPORARY_PASSWORD_EXPIRED",
                        "Temporary password has expired.",
                    )
                await users.record_login(tenant_id, user_id, now, replacement_hash)
                record = Session(
                    uuid4(), tenant_id, user_id, now, now, now + SESSION_LIFETIME
                )
                await PostgresSessionRepository(session).add(record, token_hash=digest)
                resolved = ResolvedSession(
                    record.id,
                    tenant_id,
                    user_id,
                    latest.role,
                    latest.must_change_password,
                    record.expires_at,
                    record.last_seen_at,
                )
                profile = await self._load_profile(session, resolved)
                await self._audit(session, "LOGIN", "SUCCESS", correlation_id, resolved)
                return profile
        except PermissionError:
            raise invalid_credentials() from None

    async def profile(self, digest: bytes) -> AuthProfile:
        initial = await self._resolve(digest)
        try:
            async with self._uow.authenticated(self._scope(initial)) as session:
                current = await self._resolve_in(session, digest)
                profile = await self._load_profile(session, current)
                repo = PostgresSessionRepository(session)
                now = await self._now(session)
                if current.last_seen_at + SESSION_TOUCH_INTERVAL <= now:
                    await repo.touch(
                        current.tenant_id,
                        current.user_id,
                        current.session_id,
                        now=now,
                    )
                    current = await self._resolve_in(session, digest)
                    return await self._load_profile(session, current)
                return profile
        except PermissionError:
            raise unauthenticated() from None

    async def logout(self, digest: bytes, correlation_id: UUID) -> None:
        initial = await self._resolve(digest)
        try:
            async with self._uow.authenticated(self._scope(initial)) as session:
                users = PostgresUserRepository(session)
                if not await users.lock(initial.tenant_id, initial.user_id):
                    raise unauthenticated()
                current = await self._resolve_in(session, digest)
                await self._tenant(session, current.tenant_id)
                if not await PostgresSessionRepository(session).revoke(
                    current.tenant_id,
                    current.user_id,
                    current.session_id,
                    now=await self._now(session),
                    reason="LOGOUT",
                ):
                    raise unauthenticated()
                await self._audit(session, "LOGOUT", "SUCCESS", correlation_id, current)
        except PermissionError:
            raise unauthenticated() from None

    async def change_password(
        self, digest: bytes, verified: LoginUser, new_hash: str, correlation_id: UUID
    ) -> None:
        initial = await self._resolve(digest)
        tenant_id, user_id = initial.tenant_id, initial.user_id
        try:
            async with self._uow.authenticated(self._scope(initial)) as session:
                users = PostgresUserRepository(session)
                if not await users.lock(tenant_id, user_id):
                    raise unauthenticated()
                current = await self._resolve_in(session, digest)
                user = await users.get(tenant_id, user_id)
                if user is None or await self._lookup(session, user.email) != verified:
                    raise invalid_credentials()
                now = await self._now(session)
                await users.replace_password(tenant_id, user_id, new_hash, now)
                await PostgresSessionRepository(session).revoke_all(
                    tenant_id, user_id, now=now, reason="PASSWORD_CHANGED"
                )
                await self._audit(
                    session, "PASSWORD_CHANGE", "SUCCESS", correlation_id, current
                )
        except PermissionError:
            raise unauthenticated() from None

    async def record_failed_login(self, correlation_id: UUID) -> None:
        async with self._uow.unscoped() as session:
            await self._audit(session, "LOGIN", "DENIED", correlation_id)

    async def _lookup(self, session: AsyncSession, email: str) -> LoginUser | None:
        return await PostgresPreAuthLookup(session).lookup_login_user(
            self._tenant_slug, email
        )

    async def _resolve(self, digest: bytes) -> ResolvedSession:
        async with self._uow.unscoped() as session:
            return await self._resolve_in(session, digest)

    async def _resolve_in(
        self, session: AsyncSession, digest: bytes
    ) -> ResolvedSession:
        resolved = await PostgresPreAuthLookup(session).resolve_session(digest)
        if resolved is None:
            raise unauthenticated()
        return resolved

    def _scope(self, session: ResolvedSession) -> AuthorizationContext:
        return AuthorizationContext(session.tenant_id, session.user_id)

    async def _now(self, session: AsyncSession) -> datetime:
        return cast(
            datetime,
            (await session.execute(text("SELECT clock_timestamp()"))).scalar_one(),
        )

    async def _load_profile(
        self, session: AsyncSession, identity: ResolvedSession
    ) -> AuthProfile:
        user = await PostgresUserRepository(session).get(
            identity.tenant_id, identity.user_id
        )
        tenant = await self._tenant(session, identity.tenant_id)
        if user is None:
            raise unauthenticated()
        return AuthProfile(
            AuthContext(
                user.tenant_id,
                user.id,
                user.role,
                identity.session_id,
                user.must_change_password,
            ),
            user,
            tenant,
            identity.expires_at,
        )

    async def _tenant(self, session: AsyncSession, tenant_id: UUID) -> Tenant:
        tenant = await PostgresTenantRepository(session).get(tenant_id)
        if tenant is None or tenant.slug != self._tenant_slug:
            raise unauthenticated()
        return tenant

    async def _audit(
        self,
        session: AsyncSession,
        event: str,
        outcome: str,
        correlation_id: UUID,
        identity: ResolvedSession | None = None,
    ) -> None:
        await session.execute(
            text(
                "INSERT INTO audit.events (tenant_id, actor_user_id, actor_type, event_type, "
                "resource_type, resource_id, outcome, correlation_id, metadata) "
                "VALUES (:tenant, :user_id, :actor, :event, 'session', :resource, :outcome, :correlation, '{}'::jsonb)"
            ),
            {
                "tenant": identity.tenant_id if identity else None,
                "user_id": identity.user_id if identity else None,
                "actor": "USER" if identity else "ANONYMOUS",
                "event": event,
                "resource": identity.session_id if identity else None,
                "outcome": outcome,
                "correlation": correlation_id,
            },
        )
