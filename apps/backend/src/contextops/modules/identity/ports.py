from datetime import datetime
from typing import Protocol
from uuid import UUID

from .domain import LoginUser, NewUser, ResolvedSession, Session, Tenant, User


class TenantRepository(Protocol):
    async def get(self, tenant_id: UUID) -> Tenant | None: ...


class UserRepository(Protocol):
    async def get(self, tenant_id: UUID, user_id: UUID) -> User | None: ...
    async def add(self, user: NewUser, *, password_hash: str) -> None: ...


class SessionRepository(Protocol):
    async def get(
        self, tenant_id: UUID, user_id: UUID, session_id: UUID
    ) -> Session | None: ...
    async def add(self, session: Session, *, token_hash: bytes) -> None: ...
    async def touch(
        self, tenant_id: UUID, user_id: UUID, session_id: UUID, *, now: datetime
    ) -> bool: ...
    async def revoke(
        self,
        tenant_id: UUID,
        user_id: UUID,
        session_id: UUID,
        *,
        now: datetime,
        reason: str,
    ) -> bool: ...
    async def revoke_all(
        self, tenant_id: UUID, user_id: UUID, *, now: datetime, reason: str
    ) -> int: ...


class PreAuthLookup(Protocol):
    async def lookup_login_user(
        self, tenant_slug: str, email: str
    ) -> LoginUser | None: ...
    async def resolve_session(self, token_hash: bytes) -> ResolvedSession | None: ...


class PasswordHashing(Protocol):
    def hash(self, password: str) -> str: ...
    def verify(self, password: str, encoded_hash: str) -> bool: ...
    def needs_rehash(self, encoded_hash: str) -> bool: ...
