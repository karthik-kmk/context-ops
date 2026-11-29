import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from contextops.bootstrap import api
from contextops.shared.config import Settings
from contextops.shared.database import (
    AuthorizationContext,
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)

pytestmark = pytest.mark.skipif(
    os.getenv("CONTEXTOPS_DATABASE_INTEGRATION") != "1",
    reason="requires the disposable Flyway database and synthetic security fixtures",
)

EMPLOYEE_A = AuthorizationContext(UUID(int=1), UUID(int=0x12))
EMPLOYEE_B = AuthorizationContext(UUID(int=1), UUID(int=0x14))
ADMIN_OTHER_TENANT = AuthorizationContext(UUID(int=2), UUID(int=0x21))
PRIVATE_A = UUID("00000000-0000-0000-0000-000000000102")
OTHER_TENANT_DOCUMENT = UUID("00000000-0000-0000-0000-000000000105")


@asynccontextmanager
async def database(pool_size: int = 1) -> AsyncIterator[UnitOfWork]:
    engine = create_database_engine(
        Settings(postgres_pool_size=pool_size, postgres_max_overflow=0)
    )
    try:
        yield UnitOfWork(create_session_factory(engine))
    finally:
        await engine.dispose()


async def document_visible(session: AsyncSession, document_id: UUID) -> bool:
    return bool(
        await session.scalar(
            text("SELECT EXISTS (SELECT 1 FROM knowledge.documents WHERE id = :id)"),
            {"id": document_id},
        )
    )


async def insert_document(session: AsyncSession, document_id: UUID) -> None:
    await session.execute(
        text(
            "INSERT INTO knowledge.documents (id, tenant_id, owner_user_id, name, visibility) "
            "VALUES (:id, :tenant, :owner, 'Transaction fixture', 'PRIVATE')"
        ),
        {
            "id": document_id,
            "tenant": EMPLOYEE_A.tenant_id,
            "owner": EMPLOYEE_A.user_id,
        },
    )


def test_commit_rollback_and_physical_connection_reuse() -> None:
    async def exercise() -> None:
        committed = uuid4()
        rolled_back = uuid4()
        async with database() as unit_of_work:
            async with unit_of_work.authenticated(EMPLOYEE_A) as session:
                pid = await session.scalar(text("SELECT pg_backend_pid()"))
                identity = await session.execute(
                    text("SELECT current_user, session_user")
                )
                assert tuple(identity.one()) == ("contextops_app", "contextops_app")
                assert await document_visible(session, PRIVATE_A)
                assert not await document_visible(session, OTHER_TENANT_DOCUMENT)
                await insert_document(session, committed)

            with pytest.raises(RuntimeError, match="fixture rollback"):
                async with unit_of_work.authenticated(EMPLOYEE_A) as session:
                    assert await session.scalar(text("SELECT pg_backend_pid()")) == pid
                    assert await document_visible(session, committed)
                    await insert_document(session, rolled_back)
                    raise RuntimeError("fixture rollback")

            async with unit_of_work.authenticated(EMPLOYEE_B) as session:
                assert await session.scalar(text("SELECT pg_backend_pid()")) == pid
                assert (
                    await session.scalar(text("SELECT identity.current_user_id()"))
                    == EMPLOYEE_B.user_id
                )
                assert not await document_visible(session, PRIVATE_A)
                assert not await document_visible(session, committed)

            async with unit_of_work.authenticated(ADMIN_OTHER_TENANT) as session:
                assert await session.scalar(text("SELECT pg_backend_pid()")) == pid
                assert await document_visible(session, OTHER_TENANT_DOCUMENT)
                assert not await document_visible(session, PRIVATE_A)

            async with unit_of_work.unscoped() as session:
                assert await session.scalar(text("SELECT pg_backend_pid()")) == pid
                values = await session.execute(
                    text(
                        "SELECT nullif(current_setting('app.tenant_id', true), ''), "
                        "nullif(current_setting('app.user_id', true), '')"
                    )
                )
                assert tuple(values.one()) == (None, None)
                assert (
                    await session.scalar(
                        text("SELECT count(*) FROM knowledge.documents")
                    )
                    == 0
                )

            async with unit_of_work.authenticated(EMPLOYEE_A) as session:
                assert await document_visible(session, committed)
                assert not await document_visible(session, rolled_back)

    asyncio.run(exercise())


def test_cancellation_rolls_back_and_returns_checkout() -> None:
    async def exercise() -> None:
        cancelled_document = uuid4()
        wrote = asyncio.Event()
        hold = asyncio.Event()
        async with database() as unit_of_work:

            async def cancel_me() -> None:
                async with unit_of_work.authenticated(EMPLOYEE_A) as session:
                    await insert_document(session, cancelled_document)
                    wrote.set()
                    await hold.wait()

            task = asyncio.create_task(cancel_me())
            try:
                await asyncio.wait_for(wrote.wait(), 5)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

            async with asyncio.timeout(5):
                async with unit_of_work.unscoped() as session:
                    assert (
                        await session.scalar(text("SELECT identity.current_user_id()"))
                        is None
                    )
                async with unit_of_work.authenticated(EMPLOYEE_A) as session:
                    assert not await document_visible(session, cancelled_document)

    asyncio.run(exercise())


def test_concurrent_units_use_independent_sessions() -> None:
    async def exercise() -> None:
        async with database(pool_size=2) as unit_of_work:
            barrier = asyncio.Barrier(2)

            async def observe(
                context: AuthorizationContext,
            ) -> tuple[AsyncSession, int]:
                async with unit_of_work.authenticated(context) as session:
                    await barrier.wait()
                    row = await session.execute(
                        text("SELECT pg_backend_pid(), identity.current_user_id()")
                    )
                    pid, user_id = row.one()
                    assert user_id == context.user_id
                    assert await document_visible(session, PRIVATE_A) == (
                        context == EMPLOYEE_A
                    )
                    return session, pid

            async with asyncio.timeout(5):
                left, right = await asyncio.gather(
                    observe(EMPLOYEE_A), observe(EMPLOYEE_B)
                )
            assert left[0] is not right[0]
            assert left[1] != right[1]

    asyncio.run(exercise())


def test_invalid_context_and_unscoped_forbidden_operations() -> None:
    async def exercise() -> None:
        async with database() as unit_of_work:
            with pytest.raises(TypeError, match="requires tenant and user UUIDs"):
                AuthorizationContext("malformed", EMPLOYEE_A.user_id)  # type: ignore[arg-type]
            with pytest.raises(TypeError, match="trusted authorization context"):
                async with unit_of_work.authenticated(None):  # type: ignore[arg-type]
                    pytest.fail("Missing context entered a transaction")
            for context in (
                AuthorizationContext(ADMIN_OTHER_TENANT.tenant_id, EMPLOYEE_A.user_id),
                AuthorizationContext(EMPLOYEE_A.tenant_id, uuid4()),
            ):
                with pytest.raises(PermissionError, match="inactive or invalid"):
                    async with unit_of_work.authenticated(context):
                        pytest.fail("Invalid identity entered a transaction")

            for statement in (
                "SELECT password_hash FROM identity.users",
                "SELECT token_hash FROM identity.sessions",
                "SELECT * FROM checkpoints.checkpoints",
                "UPDATE audit.events SET metadata = '{}'::jsonb WHERE false",
                "CREATE SCHEMA transaction_probe",
                "SET ROLE contextops_migrator",
            ):
                with pytest.raises(DBAPIError) as error:
                    async with unit_of_work.unscoped() as session:
                        await session.execute(text(statement))
                assert getattr(error.value.orig, "sqlstate", None) == "42501"

    asyncio.run(exercise())


def test_fastapi_lifespan_disposes_real_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    disposed = []

    def tracked_engine(settings: Settings) -> AsyncEngine:
        engine = create_database_engine(settings)
        event.listen(engine.sync_engine, "engine_disposed", disposed.append)
        return engine

    async def valkey_up() -> bool:
        return True

    monkeypatch.setattr(api, "create_database_engine", tracked_engine)
    with TestClient(api.create_app(valkey_probe=valkey_up)) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").json()["dependencies"]["postgres"] == "up"
        assert not disposed
    assert len(disposed) == 1
