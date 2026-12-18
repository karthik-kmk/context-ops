"""Worker-only proposal transactions. The execution and action are locked together."""

from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contextops.modules.integrations.mail import ConnectionRef
from contextops.shared.database import AuthorizationContext, UnitOfWork

from .proposals import Binding, Decision, DispatchRequest, Intent, payload_hash


async def _lock(
    db: AsyncSession,
    owner: AuthorizationContext,
    execution: UUID,
    connection: ConnectionRef,
) -> str:
    if not await db.scalar(text("SELECT identity.lock_active_dispatch_owner()")):
        raise PermissionError
    params = dict(
        t=owner.tenant_id,
        u=owner.user_id,
        e=execution,
        c=connection.id,
        v=connection.version,
    )
    if not await db.scalar(
        text("""
        SELECT 1 FROM integrations.connections WHERE tenant_id=:t AND user_id=:u
        AND id=:c AND connection_version=:v AND provider='GMAIL' AND status='CONNECTED'
        FOR SHARE
    """),
        params,
    ):
        raise PermissionError
    # Match cancellation's conversation-first lock order.
    if not await db.scalar(
        text("""
        SELECT 1 FROM agent.conversations c JOIN agent.executions e ON c.id=e.conversation_id
        WHERE e.id=:e AND e.tenant_id=:t AND e.user_id=:u AND c.mode='AGENT'
          AND c.deleted_at IS NULL FOR UPDATE OF c
    """),
        params,
    ):
        raise PermissionError
    status = await db.scalar(
        text("""
        SELECT status FROM agent.executions WHERE id=:e AND tenant_id=:t AND user_id=:u
        AND cancel_requested_at IS NULL AND status IN ('RUNNING','AWAITING_APPROVAL')
        FOR UPDATE
    """),
        params,
    )
    if not status:
        raise PermissionError
    return str(status)


class PostgresProposals:
    def __init__(
        self,
        uow: UnitOfWork,
        suspend: Callable[[AsyncSession, UUID], Awaitable[None]] | None = None,
    ):
        self.uow = uow
        self.suspend = suspend

    async def propose(
        self,
        owner: AuthorizationContext,
        execution: UUID,
        connection: ConnectionRef,
        intent: Intent,
        active_ms: int,
    ) -> Binding:
        digest = intent.digest(connection)
        async with self.uow.authenticated(owner) as db:
            status = await _lock(db, owner, execution, connection)
            action_id, version_id = uuid4(), uuid4()
            params = dict(
                t=owner.tenant_id,
                u=owner.user_id,
                e=execution,
                c=connection.id,
                v=connection.version,
                op=intent.operation,
                h=bytes.fromhex(digest),
                payload=intent.email().model_dump_json(exclude_none=True),
                a=action_id,
                version=version_id,
                ms=active_ms,
            )
            existing = (
                await db.execute(
                    text("""
                SELECT a.id,v.id AS version_id,v.payload_hash,a.status,a.expires_at>clock_timestamp() AS live,
                       a.connection_id,a.connection_version,a.action_type,v.payload=CAST(:payload AS jsonb) AS matches
                -- Replaying the proposal checkpoint must recover its original binding
                -- even when an employee has since edited the current version.
                FROM actions.actions a JOIN actions.action_versions v ON v.action_id=a.id
                WHERE a.execution_id=:e AND v.version_number=1 AND v.payload_schema_version=1
                FOR UPDATE OF a
            """),
                    params,
                )
            ).one_or_none()
            if existing:
                if (
                    status != "AWAITING_APPROVAL"
                    or not existing.live
                    or not existing.matches
                    or existing.status
                    not in ("AWAITING_APPROVAL", "APPROVED", "REJECTED")
                    or existing.payload_hash != params["h"]
                    or existing.action_type != intent.operation
                    or (existing.connection_id, existing.connection_version)
                    != (connection.id, connection.version)
                ):
                    raise PermissionError
                return Binding(
                    action_id=existing.id,
                    version_id=existing.version_id,
                    payload_hash=digest,
                )
            if status != "RUNNING" or not 0 <= active_ms < 180000:
                raise PermissionError
            await db.execute(
                text("""
                INSERT INTO actions.actions(id,tenant_id,user_id,execution_id,connection_id,connection_version,
                    action_type,origin,status,current_version_id,idempotency_key,expires_at)
                VALUES(:a,:t,:u,:e,:c,:v,:op,'AGENT','AWAITING_APPROVAL',:version,:e,now()+interval '24 hours')
            """),
                params,
            )
            await db.execute(
                text("""
                INSERT INTO actions.action_versions(id,tenant_id,user_id,action_id,version_number,payload,payload_hash,created_by)
                VALUES(:version,:t,:u,:a,1,CAST(:payload AS jsonb),:h,'AGENT')
            """),
                params,
            )
            await db.execute(
                text("""
                UPDATE agent.executions SET status='AWAITING_APPROVAL',updated_at=now(),
                    active_processing_ms=greatest(active_processing_ms,:ms) WHERE id=:e
            """),
                params,
            )
            await db.execute(
                text("""
                INSERT INTO audit.events(tenant_id,actor_user_id,actor_type,event_type,resource_type,resource_id,outcome,metadata,correlation_id)
                SELECT :t,:u,'USER','action.proposed','action',:a,'SUCCESS','{}',correlation_id
                FROM agent.executions WHERE id=:e
            """),
                params,
            )
            if self.suspend:
                await self.suspend(db, action_id)
            return Binding(
                action_id=action_id, version_id=version_id, payload_hash=digest
            )

    async def decision(
        self,
        owner: AuthorizationContext,
        execution: UUID,
        connection: ConnectionRef,
        binding: Binding,
    ) -> Decision:
        async with self.uow.authenticated(owner) as db:
            if await _lock(db, owner, execution, connection) != "AWAITING_APPROVAL":
                raise PermissionError
            row = (
                await db.execute(
                    text("""
                SELECT a.status,a.action_type,v.payload,v.id AS version_id,v.payload_hash,p.id AS approval_id,p.decision,
                       p.decided_at BETWEEN a.created_at AND clock_timestamp()
                       AND p.valid_until<=a.expires_at AND p.valid_until>clock_timestamp() AS valid
                FROM actions.actions a JOIN actions.action_versions v ON v.id=a.current_version_id AND v.action_id=a.id
                -- The checkpoint identifies the original proposal. Only a fresh approval
                -- matching the current immutable version can authorize an employee edit.
                JOIN actions.action_versions original ON original.action_id=a.id AND original.version_number=1
                    AND original.id=:version AND original.payload_hash=:h
                LEFT JOIN actions.action_approvals p ON p.action_id=a.id AND p.action_version_id=v.id
                    AND p.approved_by_user_id=a.user_id AND p.payload_hash=v.payload_hash
                WHERE a.execution_id=:e AND a.id=:a
                  AND a.connection_id=:c AND a.connection_version=:v AND a.expires_at>clock_timestamp()
                  AND a.origin='AGENT' AND v.payload_schema_version=1
                FOR UPDATE OF a
            """),
                    dict(
                        e=execution,
                        a=binding.action_id,
                        version=binding.version_id,
                        h=bytes.fromhex(binding.payload_hash),
                        c=connection.id,
                        v=connection.version,
                    ),
                )
            ).one_or_none()
            if (
                not row
                or payload_hash(row.action_type, connection, row.payload)
                != row.payload_hash.hex()
            ):
                raise PermissionError
            if row.status == "AWAITING_APPROVAL" and row.approval_id is None:
                return None
            if not row.valid or row.decision != row.status:
                raise PermissionError
            if row.status == "REJECTED":
                return "rejected"
            if row.status != "APPROVED":
                raise PermissionError
            return DispatchRequest(
                action_id=binding.action_id,
                version_id=row.version_id,
                payload_hash=row.payload_hash.hex(),
                approval_id=row.approval_id,
                execution_id=execution,
                connection=connection,
            )
