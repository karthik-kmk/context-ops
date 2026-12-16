from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from cryptography.exceptions import InvalidTag
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text

from contextops.modules.identity.auth import AuthError
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .crypto import Cipher, binding
from .google import Google, InvalidGrant, Refreshed
from .lifecycle import audit, serialize


@dataclass(frozen=True, repr=False)
class Access:
    connection_id: UUID
    connection_version: int
    token: SecretStr
    credential_version: int


@dataclass(frozen=True, repr=False)
class Snapshot:
    id: UUID
    connection_version: int
    credential_version: int
    fresh: bool
    data: bytes
    nonce: bytes


def reconnect() -> AuthError:
    return AuthError(409, "GMAIL_REAUTH_REQUIRED", "Reconnect Gmail.")


@dataclass(frozen=True)
class TokenProvider:
    uow: UnitOfWork
    cipher: Cipher
    google: Google
    valkey: Redis | None

    async def _read(
        self, owner: AuthorizationContext, rejected: Access | None = None
    ) -> Snapshot:
        async with self.uow.authenticated(owner) as db:
            # Lock the connection first so credentials are read from a new
            # statement snapshot after any concurrent reconnect has committed.
            connection = (
                await db.execute(
                    text("""
                SELECT id,status,connection_version FROM integrations.connections
                WHERE tenant_id=:tenant AND user_id=:employee AND provider='GMAIL' FOR SHARE
            """),
                    dict(tenant=owner.tenant_id, employee=owner.user_id),
                )
            ).first()
            if not connection or connection.status == "DISCONNECTED":
                raise AuthError(409, "GMAIL_NOT_CONNECTED", "Connect Gmail.")
            if connection.status != "CONNECTED":
                raise reconnect()
            if rejected and (connection.id, connection.connection_version) != (
                rejected.connection_id,
                rejected.connection_version,
            ):
                raise reconnect()
            row = (
                await db.execute(
                    text("""
                SELECT k.credential_version,k.encryption_key_version,
                    k.access_token_expires_at>clock_timestamp()+interval '60 seconds' AS fresh,
                    k.encrypted_access_token,k.access_token_nonce,k.encrypted_refresh_token,k.refresh_token_nonce
                FROM integrations.credentials k WHERE k.connection_id=:id FOR SHARE
            """),
                    dict(id=connection.id),
                )
            ).first()
            if not row or row.encryption_key_version != 1:
                raise reconnect()
            fresh = row.fresh and (
                rejected is None
                or row.credential_version != rejected.credential_version
            )
            return Snapshot(
                connection.id,
                connection.connection_version,
                row.credential_version,
                fresh,
                row.encrypted_access_token if fresh else row.encrypted_refresh_token,
                row.access_token_nonce if fresh else row.refresh_token_nonce,
            )

    def _decrypt(self, owner: AuthorizationContext, row: Snapshot) -> str:
        try:
            return self.cipher.open(
                row.data,
                row.nonce,
                binding(owner, row.id, "access" if row.fresh else "refresh"),
            )
        except (ValueError, InvalidTag):
            raise reconnect() from None

    async def verify(self, owner: AuthorizationContext, access: Access) -> None:
        await self._read(owner, access)

    async def revoked(self, owner: AuthorizationContext, access: Access) -> None:
        row = await self._read(owner, access)
        if row.credential_version == access.credential_version:
            await self._persist(owner, row, datetime.now(UTC), None)

    async def access(
        self, owner: AuthorizationContext, rejected: Access | None = None
    ) -> Access:
        row = await self._read(owner, rejected)
        if row.fresh:
            return Access(
                row.id,
                row.connection_version,
                SecretStr(self._decrypt(owner, row)),
                row.credential_version,
            )
        async with serialize(self.valkey, owner, "refresh"):
            current = await self._read(owner, rejected)
            if (current.id, current.connection_version) != (
                row.id,
                row.connection_version,
            ):
                raise reconnect()
            if not current.fresh:
                issued = datetime.now(UTC)
                try:
                    result = await self.google.refresh(self._decrypt(owner, current))
                except InvalidGrant:
                    await self._persist(owner, current, issued, None)
                    raise reconnect() from None
                await self._persist(owner, current, issued, result)
        # Releasing a distributed lock awaits Valkey. Recheck after that wait.
        latest = await self._read(owner)
        if (latest.id, latest.connection_version) != (row.id, row.connection_version):
            raise reconnect()
        if not latest.fresh:
            raise AuthError(
                503, "GMAIL_UNAVAILABLE", "Gmail is temporarily unavailable."
            )
        return Access(
            latest.id,
            latest.connection_version,
            SecretStr(self._decrypt(owner, latest)),
            latest.credential_version,
        )

    async def _persist(
        self,
        owner: AuthorizationContext,
        row: Snapshot,
        issued: datetime,
        result: Refreshed | None,
    ) -> None:
        async with self.uow.authenticated(owner) as db:
            params = dict(
                id=row.id,
                version=row.connection_version,
                credential=row.credential_version,
                tenant=owner.tenant_id,
                employee=owner.user_id,
            )
            if not await db.scalar(
                text("""
                SELECT c.id FROM integrations.connections c JOIN integrations.credentials k ON k.connection_id=c.id
                WHERE c.tenant_id=:tenant AND c.user_id=:employee AND c.id=:id AND c.status='CONNECTED'
                    AND c.connection_version=:version AND k.credential_version=:credential FOR UPDATE OF c,k
            """),
                params,
            ):
                raise reconnect()
            if result is None:
                await db.execute(
                    text("""
                    UPDATE integrations.connections SET status='REAUTH_REQUIRED',
                        last_error_code='GMAIL_REAUTH_REQUIRED',updated_at=now() WHERE id=:id
                """),
                    params,
                )
                await audit(db, row.id, "gmail.reauth_required")
                return
            expires = issued + timedelta(seconds=result.expires_in)
            if expires <= datetime.now(UTC):
                raise AuthError(502, "GMAIL_INVALID_RESPONSE", "Expired Gmail token.")
            access, an = self.cipher.seal(
                result.access_token.get_secret_value(), binding(owner, row.id, "access")
            )
            refresh, rn = row.data, row.nonce
            if result.refresh_token:
                refresh, rn = self.cipher.seal(
                    result.refresh_token.get_secret_value(),
                    binding(owner, row.id, "refresh"),
                )
            await db.execute(
                text("""
                UPDATE integrations.credentials SET encrypted_access_token=:access,access_token_nonce=:an,
                    encrypted_refresh_token=:refresh,refresh_token_nonce=:rn,access_token_expires_at=:expires,
                    credential_version=credential_version+1,last_refreshed_at=now(),updated_at=now()
                WHERE connection_id=:id
            """),
                dict(
                    id=row.id,
                    access=access,
                    an=an,
                    refresh=refresh,
                    rn=rn,
                    expires=expires,
                ),
            )
            await audit(db, row.id, "gmail.refreshed")
