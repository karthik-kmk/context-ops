import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.asyncio.lock import Lock
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.modules.actions.invalidation import cancel_undispatched
from contextops.modules.identity.auth import AuthError
from contextops.modules.identity.auth_api import correlation_id
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .crypto import Cipher, binding
from .google import Google


class Connection(BaseModel):
    provider: Literal["GMAIL"] = "GMAIL"
    status: Literal["NOT_CONNECTED", "CONNECTED", "DISCONNECTED", "REAUTH_REQUIRED"] = (
        "NOT_CONNECTED"
    )
    connection_id: UUID | None = None
    provider_email: str | None = None
    granted_scopes: list[str] = []
    connected_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error_code: str | None = None


async def status(uow: UnitOfWork, owner: AuthorizationContext) -> Connection:
    async with uow.authenticated(owner) as db:
        row = (
            (
                await db.execute(
                    text("""
            SELECT id AS connection_id,status,provider_email,granted_scopes,connected_at,last_success_at,last_error_code
            FROM integrations.connections WHERE tenant_id=:tenant AND user_id=:employee AND provider='GMAIL'
        """),
                    dict(tenant=owner.tenant_id, employee=owner.user_id),
                )
            )
            .mappings()
            .one_or_none()
        )
        return Connection.model_validate(row) if row else Connection()


async def audit(db: AsyncSession, connection: UUID, event: str) -> None:
    await db.execute(
        text("""
        INSERT INTO audit.events(tenant_id,actor_user_id,actor_type,event_type,resource_type,resource_id,outcome,metadata,correlation_id)
        VALUES(identity.current_tenant_id(),identity.current_user_id(),'USER',:event,'gmail',:connection,'SUCCESS','{}',:correlation)
    """),
        dict(connection=connection, event=event, correlation=correlation_id()),
    )


@asynccontextmanager
async def serialize(
    client: Redis | None, owner: AuthorizationContext, operation: str
) -> AsyncIterator[Lock]:
    # One Gmail connection per owner, including before the first connection exists.
    unavailable = AuthError(
        503, "GMAIL_UNAVAILABLE", "Gmail is temporarily unavailable."
    )
    if client is None:
        raise unavailable
    lock = client.lock(
        f"contextops:gmail:{operation}:{owner.tenant_id}:{owner.user_id}",
        timeout=60,
        blocking_timeout=12,
        thread_local=False,
    )
    try:
        async with asyncio.timeout(13):
            acquired = await lock.acquire()
    except (RedisError, TimeoutError):
        raise unavailable from None
    if not acquired:
        raise unavailable
    try:
        yield lock
    finally:
        with suppress(RedisError):
            await lock.release()


async def disconnect(
    uow: UnitOfWork,
    owner: AuthorizationContext,
    cipher: Cipher,
    google: Google,
    lease: Lock,
) -> None:
    params = dict(tenant=owner.tenant_id, employee=owner.user_id)
    async with uow.authenticated(owner) as db:
        await db.execute(
            text("""
            DELETE FROM integrations.oauth_states WHERE tenant_id=:tenant AND user_id=:employee AND provider='GMAIL'
        """),
            params,
        )
        connection: UUID | None = await db.scalar(
            text("""
            UPDATE integrations.connections SET status='DISCONNECTED',connection_version=connection_version+1,
                disconnected_at=now(),updated_at=now(),last_error_code=NULL
            WHERE tenant_id=:tenant AND user_id=:employee AND provider='GMAIL' AND status<>'DISCONNECTED'
            RETURNING id
        """),
            params,
        )
        if connection is None:
            return
        row = (
            await db.execute(
                text("""
            DELETE FROM integrations.credentials WHERE connection_id=:id
            RETURNING encrypted_refresh_token,refresh_token_nonce,encryption_key_version
        """),
                dict(id=connection),
            )
        ).first()
        await cancel_undispatched(db, connection)
        await audit(db, connection, "gmail.disconnected")
    if row and row.encryption_key_version == 1:
        with suppress(InvalidTag, ValueError, RedisError):
            # Extend only if we still own this lease. Never revoke under a
            # successor's lock, even if the database transaction ran long.
            await lease.reacquire()
            refresh = cipher.open(
                row.encrypted_refresh_token,
                row.refresh_token_nonce,
                binding(owner, connection, "refresh"),
            )
            await google.revoke(refresh)
