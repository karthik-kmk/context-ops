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
from pydantic import BaseModel, ConfigDict, Field


class ReadGrant(BaseModel):
    # Extra fields, including future action/version/key claims, fail closed.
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
    operation: Literal["search_emails", "get_email", "get_email_thread"]
    jti: UUID
    iat: int
    exp: int
    access_token_fingerprint: str = Field(pattern="^[0-9a-f]{64}$")
    payload_hash: str = Field(pattern="^[0-9a-f]{64}$")


class Ledger(Protocol):
    async def consume(self, grant: ReadGrant) -> None: ...


class PostgresLedger:
    async def consume(self, grant: ReadGrant) -> None:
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
                 operation,payload_hash,issued_at,expires_at,consumed_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s),to_timestamp(%s),statement_timestamp())
            """,
                (
                    grant.jti,
                    grant.tenant_id,
                    grant.user_id,
                    grant.connection_id,
                    grant.connection_version,
                    grant.execution_id,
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
        try:
            claims = jwt.decode(
                signed,
                self.key,
                algorithms=["RS256"],
                issuer="contextops-backend",
                audience="contextops-gmail-mcp",
            )
            grant = ReadGrant.model_validate_json(json.dumps(claims))
            payload = json.dumps(
                normalized, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
            if (
                not token
                or grant.sub != grant.user_id
                or grant.operation != operation
                or grant.exp - grant.iat != 60
                or not grant.iat <= time.time() < grant.exp
                or not compare_digest(
                    grant.access_token_fingerprint, sha256(token.encode()).hexdigest()
                )
                or not compare_digest(
                    grant.payload_hash, sha256(payload.encode()).hexdigest()
                )
            ):
                raise ValueError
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
