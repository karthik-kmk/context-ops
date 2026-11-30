import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from test_auth_api import seed_user
from test_database import database
from test_database import pytestmark as database_mark
from test_employees_api import seed_session

from contextops.modules.identity.domain import Role, Status
from contextops.modules.identity.employees import (
    EmployeeActor,
    EmployeeChange,
    EmployeeChangeRequest,
)
from contextops.modules.identity.employees_postgres import PostgresEmployeeStore
from contextops.modules.identity.postgres import PostgresSessionRepository
from contextops.shared.config import Settings
from contextops.shared.database import AuthorizationContext, UnitOfWork

pytestmark = database_mark


@dataclass(frozen=True)
class Work:
    action: UUID
    attempt: UUID
    execution: UUID


@asynccontextmanager
async def worker(
    owner: AuthorizationContext,
) -> AsyncIterator[psycopg.AsyncConnection[psycopg.rows.TupleRow]]:
    settings = Settings()
    async with await psycopg.AsyncConnection.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user="contextops_worker",
        password=os.environ["CONTEXTOPS_WORKER_PASSWORD"],
        options="-c statement_timeout=8000",
        connect_timeout=5,
    ) as connection:
        await connection.execute(
            "SELECT set_config('app.tenant_id', %s, true), set_config('app.user_id', %s, true)",
            (str(owner.tenant_id), str(owner.user_id)),
        )
        yield connection


async def seed_work(uow: UnitOfWork, owner: AuthorizationContext) -> Work:
    ids = {
        key: uuid4()
        for key in (
            "connection",
            "action",
            "version",
            "approval",
            "attempt",
            "conversation",
            "message",
            "execution",
        )
    }
    values = {**ids, "tenant": owner.tenant_id, "owner": owner.user_id}
    statements = (
        "INSERT INTO agent.conversations(id,tenant_id,user_id,title,mode) "
        "VALUES (:conversation,:tenant,:owner,'Fixture','KNOWLEDGE')",
        "INSERT INTO agent.messages(id,tenant_id,user_id,conversation_id,sequence_number,role,content,status) "
        "VALUES (:message,:tenant,:owner,:conversation,1,'USER','Fixture','COMPLETED')",
        "INSERT INTO agent.executions(id,tenant_id,user_id,conversation_id,input_message_id,llm_provider,llm_model,correlation_id) "
        "VALUES (:execution,:tenant,:owner,:conversation,:message,'fixture','fixture',gen_random_uuid())",
        "INSERT INTO integrations.connections(id,tenant_id,user_id,provider,provider_account_id,provider_email,status,granted_scopes,connected_at) "
        "VALUES (:connection,:tenant,:owner,'GMAIL','fixture','fixture@example.invalid','CONNECTED',ARRAY[]::text[],now())",
        "INSERT INTO actions.actions(id,tenant_id,user_id,connection_id,connection_version,action_type,origin,status,current_version_id,idempotency_key,expires_at) "
        "VALUES (:action,:tenant,:owner,:connection,1,'CREATE_EMAIL_DRAFT','MANUAL','APPROVED',:version,gen_random_uuid(),now()+interval '1 hour')",
        "INSERT INTO actions.action_versions(id,tenant_id,user_id,action_id,version_number,payload,payload_hash,created_by) "
        "VALUES (:version,:tenant,:owner,:action,1,'{}',sha256(convert_to('fixture','UTF8')),'USER')",
        "INSERT INTO actions.action_approvals(id,tenant_id,user_id,action_id,action_version_id,approved_by_user_id,decision,payload_hash,decided_at,valid_until) "
        "VALUES (:approval,:tenant,:owner,:action,:version,:owner,'APPROVED',sha256(convert_to('fixture','UTF8')),now(),now()+interval '1 hour')",
    )
    async with uow.authenticated(owner) as session:
        for statement in statements:
            await session.execute(text(statement), values)

    async with worker(owner) as connection:
        await connection.execute(
            "INSERT INTO actions.action_attempts(id,tenant_id,user_id,action_id,action_version_id,approval_id,attempt_number,status,operation_key,rfc_message_id,started_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,1,'PREPARED',gen_random_uuid(),'<fixture@example.invalid>',now())",
            (
                ids["attempt"],
                owner.tenant_id,
                owner.user_id,
                ids["action"],
                ids["version"],
                ids["approval"],
            ),
        )
    return Work(ids["action"], ids["attempt"], ids["execution"])


async def work_state(
    uow: UnitOfWork, owner: AuthorizationContext, work: Work
) -> tuple[object, ...]:
    async with uow.authenticated(owner) as session:
        row = await session.execute(
            text(
                "SELECT (SELECT status FROM actions.actions WHERE id=:action), "
                "(SELECT status FROM actions.action_attempts WHERE id=:attempt), "
                "(SELECT cancel_requested_at IS NOT NULL FROM agent.executions WHERE id=:execution)"
            ),
            {
                "action": work.action,
                "attempt": work.attempt,
                "execution": work.execution,
            },
        )
        return tuple(row.one())


async def wait_for_blocker(uow: UnitOfWork, blocker: int) -> None:
    async with asyncio.timeout(5), uow.unscoped() as session:
        while True:
            # A transaction can cache the backend list before the waiter connects.
            await session.execute(text("SELECT pg_stat_clear_snapshot()"))
            if await session.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE :blocker = ANY(pg_blocking_pids(pid)))"
                ),
                {"blocker": blocker},
            ):
                return
            await asyncio.sleep(0.02)


class PausedDeactivation(PostgresEmployeeStore):
    def __init__(self, uow: UnitOfWork) -> None:
        super().__init__(uow)
        self.paused = asyncio.Event()
        self.resume = asyncio.Event()
        self.pid = 0

    async def _audit(
        self,
        session: AsyncSession,
        actor: EmployeeActor,
        target: UUID,
        event: str,
        correlation: UUID,
    ) -> None:
        await super()._audit(session, actor, target, event, correlation)
        self.pid = await session.scalar(text("SELECT pg_backend_pid()")) or 0
        self.paused.set()
        async with asyncio.timeout(8):
            await self.resume.wait()


@pytest.mark.parametrize("dispatch_first", [False, True])
def test_dispatch_and_deactivation_serialize(dispatch_first: bool) -> None:
    admin, employee = seed_user(role=Role.ADMIN), seed_user()
    owner = AuthorizationContext(employee.tenant_id, employee.id)

    async def exercise() -> None:
        async with database(pool_size=3) as uow, asyncio.timeout(20):
            actor = await seed_session(
                uow, AuthorizationContext(admin.tenant_id, admin.id), Role.ADMIN
            )
            employee_session = await seed_session(uow, owner, Role.EMPLOYEE)
            work = await seed_work(uow, owner)
            plain = PostgresEmployeeStore(uow)
            deactivate = EmployeeChangeRequest(EmployeeChange.DEACTIVATE)

            with pytest.raises(IntegrityError):
                await plain.change(actor, owner.user_id, deactivate, None)  # type: ignore[arg-type]
            assert await work_state(uow, owner, work) == ("APPROVED", "PREPARED", False)

            if dispatch_first:
                async with asyncio.TaskGroup() as group, worker(owner) as connection:
                    fence = await connection.execute(
                        "SELECT identity.lock_active_dispatch_owner(), pg_backend_pid()"
                    )
                    locked = await fence.fetchone()
                    assert locked is not None and locked[0] is True
                    assert await (
                        await connection.execute(
                            "UPDATE actions.actions SET status='EXECUTING' WHERE id=%s AND status='APPROVED' RETURNING status",
                            (work.action,),
                        )
                    ).fetchone() == ("EXECUTING",)
                    assert await (
                        await connection.execute(
                            "UPDATE actions.action_attempts SET status='DISPATCHING', dispatch_started_at=clock_timestamp() "
                            "WHERE id=%s AND status='PREPARED' RETURNING status",
                            (work.attempt,),
                        )
                    ).fetchone() == ("DISPATCHING",)
                    deactivation = group.create_task(
                        plain.change(actor, owner.user_id, deactivate, uuid4())
                    )
                    await wait_for_blocker(uow, locked[1])
                assert (await deactivation).status is Status.INACTIVE
            else:
                paused = PausedDeactivation(uow)
                async with asyncio.TaskGroup() as group:
                    deactivation = group.create_task(
                        paused.change(actor, owner.user_id, deactivate, uuid4())
                    )
                    await paused.paused.wait()

                    async def competing_dispatch() -> bool:
                        async with worker(owner) as connection:
                            result = await (
                                await connection.execute(
                                    "SELECT identity.lock_active_dispatch_owner()"
                                )
                            ).fetchone()
                            return result == (True,)

                    dispatch = group.create_task(competing_dispatch())
                    await wait_for_blocker(uow, paused.pid)
                    paused.resume.set()
                assert (await deactivation).status is Status.INACTIVE
                assert not await dispatch

            await plain.change(
                actor,
                owner.user_id,
                EmployeeChangeRequest(EmployeeChange.REACTIVATE),
                uuid4(),
            )
            expected = (
                ("EXECUTING", "DISPATCHING", True)
                if dispatch_first
                else ("CANCELLED", "CANCELLED", True)
            )
            assert await work_state(uow, owner, work) == expected
            async with uow.authenticated(owner) as session:
                record = await PostgresSessionRepository(session).get(
                    owner.tenant_id,
                    owner.user_id,
                    employee_session.context.session_id,
                )
                assert record is not None and record.revoked_at is not None
            async with uow.authenticated(
                AuthorizationContext(admin.tenant_id, admin.id)
            ) as session:
                assert (
                    await session.scalar(
                        text(
                            "SELECT count(*) FROM audit.sanitized_events WHERE resource_id=:target AND event_type='EMPLOYEE_DEACTIVATED'"
                        ),
                        {"target": owner.user_id},
                    )
                    == 1
                )

    asyncio.run(exercise())
