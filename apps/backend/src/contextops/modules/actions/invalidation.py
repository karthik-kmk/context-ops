from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def cancel_undispatched(db: AsyncSession, connection: UUID) -> None:
    """Caller owns the connection lock and transaction. Attempts are worker-owned."""
    await db.execute(
        text("""
        UPDATE actions.actions AS a SET status='CANCELLED',updated_at=now(),completed_at=now()
        WHERE a.connection_id=:connection AND a.tenant_id=identity.current_tenant_id()
          AND a.user_id=identity.current_user_id()
          AND a.status IN ('PROPOSED','AWAITING_APPROVAL','APPROVED','EXECUTING')
          AND NOT EXISTS (
              SELECT 1 FROM actions.action_attempts t WHERE t.action_id=a.id
              AND (t.dispatch_started_at IS NOT NULL OR t.status IN ('DISPATCHING','UNCERTAIN','SUCCEEDED'))
          )
    """),
        {"connection": connection},
    )
