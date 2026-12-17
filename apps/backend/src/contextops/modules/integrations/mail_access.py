"""Short, scoped mailbox authorization checks and private cursor encoding."""

import json
from base64 import b64decode, urlsafe_b64encode
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from sqlalchemy import text

from contextops.modules.identity.auth import AuthContext, AuthError, unauthenticated
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .crypto import Cipher, binding
from .mail import ConnectionRef


async def execution_connection(
    uow: UnitOfWork, owner: AuthorizationContext
) -> ConnectionRef | None:
    """Resolve only connection identity. ExecutionMail independently verifies each grant."""
    async with uow.authenticated(owner) as db:
        row = (
            await db.execute(
                text("""
            SELECT id,connection_version FROM integrations.connections
            WHERE tenant_id=:tenant AND user_id=:employee AND provider='GMAIL' AND status='CONNECTED'
        """),
                dict(tenant=owner.tenant_id, employee=owner.user_id),
            )
        ).one_or_none()
    return ConnectionRef(*row) if row else None


async def current_connection(
    uow: UnitOfWork, actor: AuthContext, digest: bytes
) -> ConnectionRef:
    owner = AuthorizationContext(actor.tenant_id, actor.user_id)
    async with uow.authenticated(owner) as db:
        # Check the exact browser session and its current connection together.
        row = (
            await db.execute(
                text("""
            SELECT s.must_change_password,c.id,c.status,c.connection_version
            FROM identity.resolve_session(:digest) AS s
            LEFT JOIN integrations.connections AS c
                ON c.tenant_id=s.tenant_id AND c.user_id=s.user_id AND c.provider='GMAIL'
            WHERE s.session_id=:session AND s.tenant_id=:tenant AND s.user_id=:employee
        """),
                dict(
                    digest=digest,
                    session=actor.session_id,
                    tenant=actor.tenant_id,
                    employee=actor.user_id,
                ),
            )
        ).first()
    if row is None:
        raise unauthenticated()
    if row.must_change_password:
        raise AuthError(
            403, "PASSWORD_CHANGE_REQUIRED", "Change your password to continue."
        )
    if row.status in (None, "DISCONNECTED"):
        raise AuthError(409, "GMAIL_NOT_CONNECTED", "Connect Gmail.")
    if row.status != "CONNECTED":
        raise AuthError(409, "GMAIL_REAUTH_REQUIRED", "Reconnect Gmail.")
    return ConnectionRef(row.id, row.connection_version)


def encode(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@dataclass(frozen=True, repr=False)
class MailCursor:
    cipher: Cipher
    owner: AuthorizationContext
    connection: ConnectionRef

    def context(self, filters: tuple[str, ...]) -> bytes:
        purpose = json.dumps(
            ["mail-cursor", self.connection.version, *filters], separators=(",", ":")
        )
        return binding(self.owner, self.connection.id, purpose)

    def seal(self, position: str | None, filters: tuple[str, ...]) -> str | None:
        if position is None:
            return None
        # The GCM authentication tag covers both the position and the request
        # context. A signed plaintext token would disclose the provider cursor.
        data, nonce = self.cipher.seal(position, self.context(filters))
        return encode(nonce + data)

    def open(self, cursor: str | None, filters: tuple[str, ...]) -> str | None:
        if cursor is None:
            return None
        try:
            if not 39 <= len(cursor) <= 22000:
                raise ValueError
            raw = b64decode(
                cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
            )
            if encode(raw) != cursor:
                raise ValueError
            return self.cipher.open(raw[12:], raw[:12], self.context(filters))
        except (ValueError, InvalidTag):
            raise AuthError(
                400, "INVALID_MAIL_CURSOR", "Invalid mail cursor."
            ) from None
