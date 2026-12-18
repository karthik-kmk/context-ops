"""Deterministic execution transitions for the action worker, under the caller's locks."""

from secrets import token_bytes
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .execution import event
from .postgres import PostgresChatRepository


async def awaiting_action(db: AsyncSession, execution: UUID, action: UUID) -> None:
    await db.execute(
        text("""UPDATE agent.executions SET status='AWAITING_ACTION',updated_at=clock_timestamp()
        WHERE id=:e AND status='AWAITING_APPROVAL'"""),
        dict(e=execution),
    )
    await event(db, execution, "execution.resumed")
    await event(db, execution, "execution.awaiting_action", action=action)


async def complete_action(
    db: AsyncSession, execution: UUID, action: UUID, operation: str, status: str
) -> None:
    row = (
        await db.execute(
            text("""SELECT e.conversation_id FROM agent.executions e
        JOIN agent.conversations c ON c.id=e.conversation_id
        WHERE e.id=:e AND e.status IN ('AWAITING_ACTION','AWAITING_APPROVAL')
          AND c.deleted_at IS NULL"""),
            dict(e=execution),
        )
    ).one_or_none()
    if not row:
        return
    if status == "SUCCEEDED":
        content = (
            "Gmail confirmed draft creation."
            if operation == "CREATE_EMAIL_DRAFT"
            else "Gmail accepted the message for sending. Recipient delivery is unconfirmed."
        )
    elif status == "UNCERTAIN":
        content = "Gmail's result is uncertain. Check the action status before trying again. No automatic resend will occur."
    elif status == "EXPIRED":
        content = "The approval expired before Gmail dispatch."
    else:
        content = "The Gmail action could not be performed."
    repo = PostgresChatRepository(db, token_bytes(32))
    message = await repo.append_assistant(row.conversation_id, content, execution)
    await db.execute(
        text("""UPDATE agent.executions SET status='COMPLETED',completed_at=clock_timestamp(),
        updated_at=clock_timestamp() WHERE id=:e"""),
        dict(e=execution),
    )
    await event(db, execution, "action.completed", action=action)
    await event(db, execution, "message.completed", message.id)
    await event(db, execution, "execution.completed", message.id)
