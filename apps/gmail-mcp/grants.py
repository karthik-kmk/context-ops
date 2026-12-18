import asyncio
import json
import time
from hashlib import sha256
from hmac import compare_digest
from typing import Literal, Protocol
from uuid import UUID

import jwt
import psycopg
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from gmail_read.writes import (
    SCHEMAS,
    WRITES,
    Address,
    Check,
    Email,
    MessageID,
    WriteName,
    payload_hash,
)
from pydantic import BaseModel, ConfigDict, Field


class Claims(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, hide_input_in_errors=True
    )
    iss: Literal["contextops-backend"]
    aud: Literal["contextops-gmail-mcp"]
    sub: UUID
    tenant_id: UUID
    user_id: UUID
    connection_id: UUID
    connection_version: int = Field(gt=0, le=2147483647)
    execution_id: UUID | None
    jti: UUID
    iat: int
    exp: int
    access_token_fingerprint: str = Field(pattern="^[0-9a-f]{64}$")
    payload_hash: str = Field(pattern="^[0-9a-f]{64}$")


class ReadGrant(Claims):
    operation: Literal["search_emails", "get_email", "get_email_thread"]


class WriteGrant(Claims):
    operation: WriteName
    action_id: UUID
    action_version_id: UUID
    operation_key: UUID
    rfc_message_id: MessageID
    approval_expires_at: int


class CheckGrant(Claims):
    operation: Literal["reconcile_action"]
    action_id: UUID
    action_version_id: UUID
    operation_key: UUID
    rfc_message_id: MessageID
    account: Address


class Ledger(Protocol):
    async def consume(self, grant: ReadGrant | WriteGrant | CheckGrant) -> None: ...


class PostgresLedger:
    async def consume(self, grant: ReadGrant | WriteGrant | CheckGrant) -> None:
        async with await psycopg.AsyncConnection.connect(
            host="postgres",
            dbname="contextops",
            user="contextops_mcp",
            connect_timeout=3,
            options="-c statement_timeout=2000",
        ) as db:
            await db.execute(
                "SELECT set_config('mcp.tenant_id',%s,true), set_config('mcp.user_id',%s,true)",
                (str(grant.tenant_id), str(grant.user_id)),
            )
            await db.execute(
                """
                INSERT INTO integrations.mcp_execution_grants
                (jti,tenant_id,user_id,connection_id,connection_version,execution_id,
                 action_id,operation,payload_hash,issued_at,expires_at,consumed_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s),to_timestamp(%s),statement_timestamp())
            """,
                (
                    grant.jti,
                    grant.tenant_id,
                    grant.user_id,
                    grant.connection_id,
                    grant.connection_version,
                    grant.execution_id,
                    grant.action_id if not isinstance(grant, ReadGrant) else None,
                    grant.operation,
                    bytes.fromhex(grant.payload_hash),
                    grant.iat,
                    grant.exp,
                ),
            )


class Verifier:
    def __init__(self, pem: bytes, ledger: Ledger):
        key = load_pem_public_key(pem)
        if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
            raise ValueError("Invalid grant verification key")
        self.key = key
        self.ledger = ledger

    async def authorize(
        self,
        signed: str,
        token: str,
        operation: str,
        normalized: dict[str, str | int | None],
    ) -> None:
        await self._consume(signed, token, operation, normalized)

    async def authorize_write(
        self, signed: str, token: str, operation: str, email: Email
    ) -> WriteGrant:
        grant = await self._consume(signed, token, operation, email)
        if not isinstance(grant, WriteGrant):
            raise PermissionError
        return grant

    async def authorize_check(
        self, signed: str, token: str, check: Check
    ) -> CheckGrant:
        grant = await self._consume(signed, token, "reconcile_action", check)
        if not isinstance(grant, CheckGrant):
            raise PermissionError
        return grant

    async def _consume(
        self,
        signed: str,
        token: str,
        operation: str,
        normalized: dict[str, str | int | None] | Email | Check,
    ) -> ReadGrant | WriteGrant | CheckGrant:
        try:
            claims = jwt.decode(
                signed,
                self.key,
                algorithms=["RS256"],
                issuer="contextops-backend",
                audience="contextops-gmail-mcp",
            )
            grant: ReadGrant | WriteGrant | CheckGrant
            if isinstance(normalized, Check):
                grant = CheckGrant.model_validate_json(json.dumps(claims))
                email = SCHEMAS[normalized.action_type].model_validate(
                    normalized.payload
                )
                digest = payload_hash(
                    normalized.action_type,
                    grant.connection_id,
                    grant.connection_version,
                    email.model_dump(exclude_none=True),
                )
            elif isinstance(normalized, Email):
                grant = WriteGrant.model_validate_json(json.dumps(claims))
                if grant.approval_expires_at <= time.time():
                    raise ValueError
                digest = payload_hash(
                    WRITES[grant.operation],
                    grant.connection_id,
                    grant.connection_version,
                    normalized.model_dump(exclude_none=True),
                )
            else:
                grant = ReadGrant.model_validate_json(json.dumps(claims))
                payload = json.dumps(
                    normalized, sort_keys=True, separators=(",", ":"), allow_nan=False
                )
                digest = sha256(payload.encode()).hexdigest()
            if (
                not token
                or grant.sub != grant.user_id
                or grant.operation != operation
                or grant.exp - grant.iat != 60
                or not grant.iat <= time.time() < grant.exp
                or not compare_digest(
                    grant.access_token_fingerprint, sha256(token.encode()).hexdigest()
                )
            ):
                raise ValueError
            if not compare_digest(grant.payload_hash, digest):
                raise PermissionError("Payload hash mismatch")
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
            raise PermissionError("Invalid execution grant") from None
        try:
            async with asyncio.timeout(5):
                await self.ledger.consume(grant)
        except psycopg.errors.UniqueViolation:
            raise PermissionError("Execution grant already used") from None
        except (psycopg.Error, OSError):
            raise PermissionError("Grant ledger unavailable") from None
        if time.time() >= grant.exp:
            raise PermissionError("Expired execution grant")
        return grant
