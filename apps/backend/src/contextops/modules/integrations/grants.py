import json
import time
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import SecretStr
from sqlalchemy import text

from contextops.shared.database import AuthorizationContext, UnitOfWork

from .tokens import Access

_EXECUTION = text("""
    SELECT 1 FROM agent.executions
    WHERE tenant_id=:tenant AND user_id=:employee AND id=:execution
    AND status='RUNNING' AND cancel_requested_at IS NULL FOR SHARE
""")


@dataclass(frozen=True, repr=False)
class GrantIssuer:
    uow: UnitOfWork
    key: RSAPrivateKey

    @classmethod
    def from_pem(cls, uow: UnitOfWork, pem: bytes) -> "GrantIssuer":
        key = load_pem_private_key(pem, password=None)
        if not isinstance(key, RSAPrivateKey) or key.key_size < 2048:
            raise ValueError("Invalid grant signing key")
        return cls(uow, key)

    async def issue(
        self,
        owner: AuthorizationContext,
        access: Access,
        operation: str,
        normalized: dict[str, str | int | None],
        execution_id: UUID | None = None,
    ) -> SecretStr:
        token = access.token.get_secret_value()
        if (
            operation not in ("search_emails", "get_email", "get_email_thread")
            or not token
        ):
            raise PermissionError("Invalid grant request")
        payload = json.dumps(
            normalized, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        await self.verify(owner, access, execution_id)
        now = int(time.time())
        return SecretStr(
            jwt.encode(
                dict(
                    iss="contextops-backend",
                    aud="contextops-gmail-mcp",
                    sub=str(owner.user_id),
                    user_id=str(owner.user_id),
                    tenant_id=str(owner.tenant_id),
                    connection_id=str(access.connection_id),
                    connection_version=access.connection_version,
                    execution_id=str(execution_id) if execution_id else None,
                    operation=operation,
                    jti=str(uuid4()),
                    iat=now,
                    exp=now + 60,
                    access_token_fingerprint=sha256(token.encode()).hexdigest(),
                    payload_hash=sha256(payload.encode()).hexdigest(),
                ),
                self.key,
                algorithm="RS256",
            )
        )

    async def check_execution(
        self, owner: AuthorizationContext, execution_id: UUID
    ) -> None:
        async with self.uow.authenticated(owner) as db:
            if not await db.scalar(
                _EXECUTION,
                dict(
                    tenant=owner.tenant_id,
                    employee=owner.user_id,
                    execution=execution_id,
                ),
            ):
                raise PermissionError("Inactive execution")

    async def verify(
        self, owner: AuthorizationContext, access: Access, execution_id: UUID | None
    ) -> None:
        async with self.uow.authenticated(owner) as db:
            params = dict(
                tenant=owner.tenant_id,
                employee=owner.user_id,
                connection=access.connection_id,
                version=access.connection_version,
            )
            if not await db.scalar(
                text("""
                SELECT 1 FROM integrations.connections
                WHERE tenant_id=:tenant AND user_id=:employee AND provider='GMAIL'
                AND status='CONNECTED' AND id=:connection AND connection_version=:version
                FOR SHARE
            """),
                params,
            ):
                raise PermissionError("Inactive connection")
            if execution_id is not None and not await db.scalar(
                _EXECUTION,
                dict(params, execution=execution_id),
            ):
                raise PermissionError("Inactive execution")
