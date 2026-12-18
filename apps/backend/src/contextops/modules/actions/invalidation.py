from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def cancel_undispatched(db: AsyncSession, connection: UUID) -> None:
    """Caller owns the connection lock and transaction. Attempts are worker-owned."""
    cancelled = await db.scalars(
        text("""
        UPDATE actions.actions AS a SET status='CANCELLED',updated_at=now(),completed_at=now()
        WHERE a.connection_id=:connection AND a.tenant_id=identity.current_tenant_id()
          AND a.user_id=identity.current_user_id()
          AND a.status IN ('PROPOSED','AWAITING_APPROVAL','APPROVED','EXECUTING')
          AND NOT EXISTS (
              SELECT 1 FROM actions.action_attempts t WHERE t.action_id=a.id
              AND (t.dispatch_started_at IS NOT NULL OR t.status IN ('DISPATCHING','UNCERTAIN','SUCCEEDED'))
          )
        RETURNING a.execution_id
    """),
        {"connection": connection},
    )
    for execution in cancelled:
        if execution:
            await db.execute(
                text("""
                SELECT agent.cancel_owned_work(conversation_id,id) FROM agent.executions
                WHERE id=:execution AND status IN ('AWAITING_APPROVAL','AWAITING_ACTION')
            """),
                dict(execution=execution),
            )
