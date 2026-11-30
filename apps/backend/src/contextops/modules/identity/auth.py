import re
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from secrets import token_urlsafe
from typing import Protocol
from uuid import UUID

from anyio import CapacityLimiter, to_thread

from .domain import LoginUser, Role, Tenant, User
from .ports import PasswordHashing

TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def session_digest(token: str | None) -> bytes | None:
    if token is None or TOKEN_PATTERN.fullmatch(token) is None:
        return None
    return sha256(token.encode("ascii")).digest()


class AuthError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def invalid_credentials() -> AuthError:
    return AuthError(401, "INVALID_CREDENTIALS", "Invalid email or password.")


def unauthenticated() -> AuthError:
    return AuthError(401, "UNAUTHENTICATED", "Authentication is required.")


@dataclass(frozen=True, slots=True)
class AuthContext:
    tenant_id: UUID
    user_id: UUID
    role: Role
    session_id: UUID
    must_change_password: bool

    def require_password_changed(self) -> None:
        if self.must_change_password:
            raise AuthError(
                403, "PASSWORD_CHANGE_REQUIRED", "Change your password to continue."
            )


@dataclass(frozen=True, slots=True)
class AuthProfile:
    context: AuthContext
    user: User
    tenant: Tenant
    session_expires_at: datetime


@dataclass(frozen=True, slots=True)
class IssuedSession:
    profile: AuthProfile
    token: str = field(repr=False)


class AuthStore(Protocol):
    async def lookup(self, email: str) -> LoginUser | None: ...
    async def issue(
        self,
        email: str,
        verified: LoginUser,
        digest: bytes,
        correlation_id: UUID,
        replacement_hash: str | None,
    ) -> AuthProfile: ...
    async def profile(self, digest: bytes) -> AuthProfile: ...
    async def logout(self, digest: bytes, correlation_id: UUID) -> None: ...
    async def change_password(
        self, digest: bytes, verified: LoginUser, new_hash: str, correlation_id: UUID
    ) -> None: ...
    async def record_failed_login(self, correlation_id: UUID) -> None: ...


class LoginLimiter(Protocol):
    async def check(self, email: str, ip: str) -> None: ...


class Authentication:
    def __init__(
        self,
        store: AuthStore,
        hasher: PasswordHashing,
        limiter: LoginLimiter,
        dummy_hash: str,
    ) -> None:
        self._store = store
        self._hasher = hasher
        self._limiter = limiter
        self._dummy_hash = dummy_hash
        self._hash_workers = CapacityLimiter(2)

    async def login(
        self, email: str, password: str, ip: str, correlation_id: UUID
    ) -> IssuedSession:
        email = email.strip().lower()
        await self._limiter.check(email, ip)
        user = await self._store.lookup(email)
        encoded = user.password_hash if user else self._dummy_hash
        verified = await self._verify(password, encoded)
        if user is None or not verified:
            await self._store.record_failed_login(correlation_id)
            raise invalid_credentials()
        replacement = None
        if self._hasher.needs_rehash(encoded):
            replacement = await self._hash(password)
        token = token_urlsafe(32)
        profile = await self._store.issue(
            email,
            user,
            sha256(token.encode("ascii")).digest(),
            correlation_id,
            replacement,
        )
        return IssuedSession(profile, token)

    async def profile(self, token: str | None) -> AuthProfile:
        return await self._store.profile(self._digest(token))

    async def logout(self, token: str | None, correlation_id: UUID) -> None:
        await self._store.logout(self._digest(token), correlation_id)

    async def change_password(
        self, token: str | None, current: str, new: str, correlation_id: UUID
    ) -> None:
        digest = self._digest(token)
        profile = await self._store.profile(digest)
        user = await self._store.lookup(profile.user.email)
        if (
            user is None
            or (user.tenant_id, user.user_id)
            != (profile.context.tenant_id, profile.context.user_id)
            or not await self._verify(current, user.password_hash)
        ):
            raise invalid_credentials()
        await self._store.change_password(
            digest, user, await self._hash(new), correlation_id
        )

    def _digest(self, token: str | None) -> bytes:
        digest = session_digest(token)
        if digest is None:
            raise unauthenticated()
        return digest

    async def _verify(self, password: str, encoded: str) -> bool:
        return await to_thread.run_sync(
            self._hasher.verify, password, encoded, limiter=self._hash_workers
        )

    async def _hash(self, password: str) -> str:
        return await to_thread.run_sync(
            self._hasher.hash, password, limiter=self._hash_workers
        )
