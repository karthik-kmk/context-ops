"""Restricted action worker adapter. There is no public tool invocation interface."""

import asyncio
import time
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

import httpx
import jwt
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr, TypeAdapter
from sqlalchemy import text

from contextops.modules.integrations.gmail import Tokens
from contextops.modules.integrations.grants import GrantIssuer
from contextops.modules.integrations.mcp_client import (
    ENDPOINT,
    RequestTransport,
    discover,
)
from contextops.modules.integrations.tokens import Access
from contextops.shared.database import AuthorizationContext
from gmail_read.contracts import Error, Success
from gmail_read.provider import OVERALL
from gmail_read.writes import (
    WRITE_TOOLS,
    WRITES,
    Check,
    Created,
    Match,
    MessageID,
    Sent,
    WriteName,
    payload_hash,
)


@dataclass(frozen=True, repr=False)
class Attempt:
    owner: AuthorizationContext
    action_id: UUID
    version_id: UUID
    attempt_id: UUID
    claim_token: UUID
    execution_id: UUID | None


@dataclass(frozen=True)
class Outcome:
    status: Literal["NOT_EXECUTED", "CONFIRMED", "UNKNOWN"]
    code: str | None = None
    provider: Sent | Created | None = None


UNKNOWN = Outcome("UNKNOWN", "GMAIL_OUTCOME_UNCERTAIN")
DENIED = Outcome("NOT_EXECUTED", "OPERATION_NOT_AUTHORIZED")
SAFE_ERRORS = {
    "INVALID_TOOL_ARGUMENTS",
    "INVALID_EXECUTION_GRANT",
    "EXECUTION_GRANT_EXPIRED",
    "OPERATION_NOT_AUTHORIZED",
    "GMAIL_PERMISSION_DENIED",
    "GMAIL_ACCESS_TOKEN_EXPIRED",
    "GMAIL_NOT_FOUND",
    "GMAIL_UNAVAILABLE",
    "PAYLOAD_HASH_MISMATCH",
    "CREDENTIAL_BINDING_MISMATCH",
}


@dataclass(frozen=True, repr=False)
class GmailWriter:
    issuer: GrantIssuer
    tokens: Tokens
    pool: httpx.AsyncBaseTransport
    discovery: SecretStr

    async def _authorize(
        self, attempt: Attempt, access: Access, *, checking: bool = False
    ) -> tuple[WriteName, dict[str, object], SecretStr]:
        owner = attempt.owner
        params = dict(
            t=owner.tenant_id,
            u=owner.user_id,
            c=access.connection_id,
            cv=access.connection_version,
            e=attempt.execution_id,
            a=attempt.action_id,
            v=attempt.version_id,
            x=attempt.attempt_id,
            claim=attempt.claim_token,
            jti=uuid4(),
            checking=checking,
            kind="ACTION_RECONCILIATION" if checking else "ACTION_EXECUTION",
        )
        async with self.issuer.uow.authenticated(owner) as db:
            if not await db.scalar(
                text("SELECT identity.lock_active_dispatch_owner()")
            ):
                raise PermissionError
            account = await db.scalar(
                text("""SELECT provider_email FROM integrations.connections
                WHERE id=:c AND tenant_id=:t AND user_id=:u AND provider='GMAIL'
                AND status='CONNECTED' AND connection_version=:cv FOR SHARE"""),
                params,
            )
            if not account:
                raise PermissionError
            if attempt.execution_id and not checking:
                if not await db.scalar(
                    text("""SELECT 1 FROM agent.conversations c JOIN agent.executions e ON e.conversation_id=c.id
                    WHERE e.id=:e AND e.tenant_id=:t AND e.user_id=:u AND c.mode='AGENT'
                    AND c.deleted_at IS NULL FOR SHARE OF c"""),
                    params,
                ):
                    raise PermissionError
                if not await db.scalar(
                    text("""SELECT 1 FROM agent.executions WHERE id=:e
                    AND tenant_id=:t AND user_id=:u AND status='AWAITING_ACTION'
                    AND cancel_requested_at IS NULL FOR SHARE"""),
                    params,
                ):
                    raise PermissionError
            row = (
                await db.execute(
                    text("""
                SELECT a.action_type,v.payload,v.payload_hash,p.valid_until,x.operation_key,x.rfc_message_id
                FROM actions.actions a
                JOIN actions.action_versions v ON v.action_id=a.id AND v.id=a.current_version_id
                JOIN actions.action_approvals p ON p.action_id=a.id AND p.action_version_id=v.id
                  AND p.payload_hash=v.payload_hash AND p.approved_by_user_id=a.user_id
                JOIN actions.action_attempts x ON x.action_id=a.id AND x.action_version_id=v.id AND x.approval_id=p.id
                JOIN infra.jobs j ON j.resource_id=a.id AND j.tenant_id=a.tenant_id AND j.owner_user_id=a.user_id
                WHERE a.id=:a AND a.tenant_id=:t AND a.user_id=:u AND (a.status='EXECUTING' AND NOT :checking OR a.status='UNCERTAIN' AND :checking)
                  AND a.connection_id=:c AND a.connection_version=:cv AND a.execution_id IS NOT DISTINCT FROM CAST(:e AS uuid)
                  AND v.id=:v AND v.payload_schema_version=1 AND p.decision='APPROVED'
                  AND p.decided_at BETWEEN a.created_at AND clock_timestamp()
                  AND p.valid_until<=a.expires_at AND (:checking OR p.valid_until>clock_timestamp())
                  AND x.id=:x AND x.dispatch_started_at IS NOT NULL
                  AND ((NOT :checking AND x.status='DISPATCHING' AND x.completed_at IS NULL AND x.mcp_grant_jti IS NULL) OR (:checking AND x.status='UNCERTAIN'))
                  AND j.queue_name='actions' AND j.job_type=:kind
                  AND j.status='RUNNING' AND j.claim_token=:claim AND j.lease_expires_at>clock_timestamp()
                FOR UPDATE OF a,x,j
            """),
                    params,
                )
            ).one_or_none()
            if not row:
                raise PermissionError
            operation = next(
                name for name, kind in WRITES.items() if kind == row.action_type
            )
            payload = (
                WRITE_TOOLS[operation][0]
                .model_validate(row.payload)
                .model_dump(exclude_none=True)
            )
            digest = payload_hash(
                row.action_type,
                access.connection_id,
                access.connection_version,
                payload,
            )
            now = int(time.time())
            expiry = int(row.valid_until.timestamp())
            token = access.token.get_secret_value()
            if (
                not token
                or digest != row.payload_hash.hex()
                or (not checking and expiry <= now)
            ):
                raise PermissionError
            signed = SecretStr(
                jwt.encode(
                    dict(
                        iss="contextops-backend",
                        aud="contextops-gmail-mcp",
                        sub=str(owner.user_id),
                        tenant_id=str(owner.tenant_id),
                        user_id=str(owner.user_id),
                        connection_id=str(access.connection_id),
                        connection_version=access.connection_version,
                        execution_id=str(attempt.execution_id)
                        if attempt.execution_id
                        else None,
                        operation="reconcile_action" if checking else operation,
                        action_id=str(attempt.action_id),
                        action_version_id=str(attempt.version_id),
                        operation_key=str(row.operation_key),
                        rfc_message_id=TypeAdapter(MessageID).validate_python(
                            row.rfc_message_id
                        ),
                        payload_hash=digest,
                        access_token_fingerprint=sha256(token.encode()).hexdigest(),
                        jti=str(params["jti"]),
                        iat=now,
                        exp=now + 60,
                        **(
                            {"account": account}
                            if checking
                            else {"approval_expires_at": expiry}
                        ),
                    ),
                    self.issuer.key,
                    algorithm="RS256",
                )
            )
            if checking:
                return operation, payload, signed
            # Fence duplicate callers before releasing the locks. A new attempt needs worker policy.
            await db.execute(
                text(
                    "UPDATE actions.action_attempts SET mcp_grant_jti=:jti WHERE id=:x"
                ),
                params,
            )
        return operation, payload, signed

    async def reconcile(self, attempt: Attempt) -> Outcome:
        """This transport can only call the fixed, worker-only read endpoint."""
        try:
            async with asyncio.timeout(OVERALL):
                access = await self.tokens.access(attempt.owner)
                await self.tokens.verify(attempt.owner, access)
                op, payload, grant = await self._authorize(
                    attempt, access, checking=True
                )
                request = httpx.Request(
                    "POST",
                    "http://gmail-mcp:8000/internal/reconcile",
                    headers={
                        "Authorization": "Bearer " + grant.get_secret_value(),
                        "X-Gmail-Access-Token": access.token.get_secret_value(),
                        "X-Request-ID": str(uuid4()),
                    },
                    json=Check(action_type=WRITES[op], payload=payload).model_dump(),
                )
                try:
                    response = await self.pool.handle_async_request(request)
                    try:
                        if response.status_code != 200:
                            return UNKNOWN
                        match = (
                            Success[Match]
                            .model_validate_json(await response.aread())
                            .data.match
                        )
                    finally:
                        await response.aclose()
                finally:
                    request.headers.pop("Authorization", None)
                    request.headers.pop("X-Gmail-Access-Token", None)
                if match and isinstance(match, Created) == (op == "create_draft"):
                    return Outcome("CONFIRMED", provider=match)
        except Exception:
            return UNKNOWN
        return UNKNOWN

    async def dispatch(self, attempt: Attempt) -> Outcome:
        transport = None
        try:
            async with asyncio.timeout(OVERALL):
                access = await self.tokens.access(attempt.owner)
                await self.tokens.verify(attempt.owner, access)
                operation, args, grant = await self._authorize(attempt, access)
                transport = RequestTransport(
                    self.pool, self.discovery, grant, access.token
                )
                async with httpx.AsyncClient(
                    transport=transport, trust_env=False, timeout=OVERALL
                ) as http:
                    async with streamable_http_client(
                        ENDPOINT, http_client=http
                    ) as streams:
                        async with ClientSession(streams[0], streams[1]) as session:
                            await session.initialize()
                            await discover(session)
                            reply = await session.call_tool(operation, args)
                            if reply.isError:
                                failure = Error.model_validate(
                                    reply.structuredContent
                                ).error
                                if (
                                    failure.outcome == "NOT_EXECUTED"
                                    and failure.code in SAFE_ERRORS
                                ):
                                    return Outcome("NOT_EXECUTED", failure.code)
                                return UNKNOWN
                            data = (
                                WRITE_TOOLS[operation][1]
                                .model_validate(reply.structuredContent)
                                .data
                            )
                            return Outcome("CONFIRMED", provider=data)
        except (Exception, asyncio.CancelledError):
            return UNKNOWN if transport and transport.called else DENIED
