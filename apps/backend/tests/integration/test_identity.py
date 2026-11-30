import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_database import (
    ADMIN_OTHER_TENANT,
    EMPLOYEE_A,
    EMPLOYEE_B,
    database,
)
from test_database import pytestmark as database_mark

from contextops.modules.identity.domain import NewUser, Role, Session, Status
from contextops.modules.identity.models import IdentityBase
from contextops.modules.identity.postgres import (
    PostgresPreAuthLookup,
    PostgresSessionRepository,
    PostgresTenantRepository,
    PostgresUserRepository,
)
from contextops.shared.database import AuthorizationContext

pytestmark = database_mark
ADMIN = AuthorizationContext(EMPLOYEE_A.tenant_id, UUID(int=0x11))
FIXTURE_SESSION = UUID(int=0x51)


class RollbackFixture(Exception):
    pass


def test_mappings_match_flyway_columns_and_constraints() -> None:
    async def exercise() -> None:
        async with database() as uow, uow.unscoped() as session:
            for table in IdentityBase.metadata.sorted_tables:
                rows = await session.execute(
                    text(
                        "SELECT attname, format_type(atttypid, atttypmod), attnotnull, "
                        "pg_get_expr(adbin, adrelid) FROM pg_attribute "
                        "LEFT JOIN pg_attrdef ON adrelid = attrelid AND adnum = attnum "
                        "WHERE attrelid = CAST(:name AS regclass) AND attnum > 0 AND NOT attisdropped"
                    ),
                    {"name": table.fullname},
                )
                from_db = {
                    name: (kind, required, default)
                    for name, kind, required, default in rows
                }
                dialect = session.get_bind().dialect
                assert set(from_db) == set(table.columns.keys())
                for column in table.columns:
                    kind, required, default = from_db[column.name]
                    assert (
                        column.type.compile(dialect=dialect)
                        .lower()
                        .replace("varchar", "character varying")
                        == kind
                    )
                    assert required == (not column.nullable)
                    if column.server_default is None:
                        assert default is None
                    else:
                        # PostgreSQL adds a cast to literal VARCHAR defaults.
                        expected = str(column.server_default.arg)  # type: ignore[attr-defined]
                        assert default.split("::")[0] == expected
                constraints = await session.scalars(
                    text(
                        "SELECT conname FROM pg_constraint WHERE conrelid = CAST(:name AS regclass)"
                    ),
                    {"name": table.fullname},
                )
                assert {constraint.name for constraint in table.constraints} == set(
                    constraints
                )

    asyncio.run(exercise())


def test_repositories_enforce_rls_and_use_narrow_preauth_functions() -> None:
    async def exercise() -> None:
        async with database() as uow:
            async with uow.unscoped() as session:
                assert (
                    await PostgresTenantRepository(session).get(EMPLOYEE_A.tenant_id)
                    is None
                )
                assert (
                    await PostgresUserRepository(session).get(
                        EMPLOYEE_A.tenant_id, EMPLOYEE_A.user_id
                    )
                    is None
                )
                assert (
                    await PostgresSessionRepository(session).get(
                        EMPLOYEE_A.tenant_id, EMPLOYEE_A.user_id, FIXTURE_SESSION
                    )
                    is None
                )
                auth = PostgresPreAuthLookup(session)
                login = await auth.lookup_login_user(
                    "security-a", " EMPLOYEE@example.invalid "
                )
                assert login is not None and login.user_id == EMPLOYEE_A.user_id
                assert (
                    login.role is Role.EMPLOYEE
                    and login.password_hash == "synthetic-fixture"
                )
                assert (
                    await auth.lookup_login_user(
                        "security-a", "inactive@example.invalid"
                    )
                    is None
                )
                assert (
                    await auth.lookup_login_user(
                        "security-inactive", "admin@example.invalid"
                    )
                    is None
                )
                resolved = await auth.resolve_session(sha256(b"valid fixture").digest())
                assert resolved is not None and resolved.session_id == FIXTURE_SESSION
                assert (
                    await auth.resolve_session(sha256(b"idle fixture").digest()) is None
                )
                assert (
                    await auth.resolve_session(sha256(b"expired fixture").digest())
                    is None
                )

            for context in (EMPLOYEE_B, ADMIN, ADMIN_OTHER_TENANT):
                async with uow.authenticated(context) as session:
                    tenant = await PostgresTenantRepository(session).get(
                        context.tenant_id
                    )
                    assert tenant is not None and tenant.status is Status.ACTIVE
                    user = await PostgresUserRepository(session).get(
                        EMPLOYEE_A.tenant_id, EMPLOYEE_A.user_id
                    )
                    assert (user is not None) == (context == ADMIN)
                    sessions = PostgresSessionRepository(session)
                    assert (
                        await sessions.get(
                            EMPLOYEE_A.tenant_id, EMPLOYEE_A.user_id, FIXTURE_SESSION
                        )
                        is None
                    )
                    assert not await sessions.revoke(
                        EMPLOYEE_A.tenant_id,
                        EMPLOYEE_A.user_id,
                        FIXTURE_SESSION,
                        now=datetime.now(UTC),
                        reason="fixture",
                    )

    asyncio.run(exercise())


def test_identity_writes_and_rollback() -> None:
    async def exercise() -> None:
        now = datetime.now(UTC)
        user_id = uuid4()
        token_hash = sha256(user_id.bytes).digest()
        record = Session(
            uuid4(),
            EMPLOYEE_A.tenant_id,
            EMPLOYEE_A.user_id,
            now - timedelta(minutes=10),
            now - timedelta(minutes=5),
            now + timedelta(hours=1),
        )
        async with database() as uow:
            with pytest.raises(RollbackFixture):
                async with uow.authenticated(ADMIN) as session:
                    users = PostgresUserRepository(session)
                    existing = await users.get(EMPLOYEE_A.tenant_id, EMPLOYEE_A.user_id)
                    assert existing is not None
                    await users.add(
                        NewUser(
                            user_id,
                            existing.tenant_id,
                            f"{user_id}@example.invalid",
                            "Fixture employee",
                        ),
                        password_hash="fixture",
                    )
                    created = await users.get(EMPLOYEE_A.tenant_id, user_id)
                    assert created is not None and created.role is Role.EMPLOYEE
                    raise RollbackFixture

            with pytest.raises(RollbackFixture):
                async with uow.authenticated(EMPLOYEE_A) as session:
                    sessions = PostgresSessionRepository(session)
                    await sessions.add(record, token_hash=token_hash)
                    assert (
                        await sessions.get(record.tenant_id, record.user_id, record.id)
                        == record
                    )
                    assert await sessions.touch(
                        record.tenant_id, record.user_id, record.id, now=now
                    )
                    assert not await sessions.touch(
                        record.tenant_id, record.user_id, record.id, now=now
                    )
                    auth = PostgresPreAuthLookup(session)
                    assert await auth.resolve_session(token_hash) is not None
                    assert await sessions.revoke(
                        record.tenant_id,
                        record.user_id,
                        record.id,
                        now=now,
                        reason="fixture",
                    )
                    assert await auth.resolve_session(token_hash) is None
                    assert not await sessions.revoke(
                        record.tenant_id,
                        record.user_id,
                        record.id,
                        now=now,
                        reason="fixture",
                    )
                    assert (
                        await sessions.revoke_all(
                            record.tenant_id, record.user_id, now=now, reason="fixture"
                        )
                        >= 1
                    )
                    raise RollbackFixture

            for context in (EMPLOYEE_B, ADMIN_OTHER_TENANT, None):
                with pytest.raises(DBAPIError) as denied:
                    transaction = (
                        uow.authenticated(context) if context else uow.unscoped()
                    )
                    async with transaction as session:
                        await PostgresSessionRepository(session).add(
                            record, token_hash=token_hash
                        )
                assert getattr(denied.value.orig, "sqlstate", None) == "42501"

            async with uow.authenticated(ADMIN) as session:
                assert (
                    await PostgresUserRepository(session).get(
                        EMPLOYEE_A.tenant_id, user_id
                    )
                    is None
                )
            async with uow.authenticated(EMPLOYEE_A) as session:
                assert (
                    await PostgresSessionRepository(session).get(
                        record.tenant_id, record.user_id, record.id
                    )
                    is None
                )
                assert (
                    await PostgresPreAuthLookup(session).resolve_session(
                        sha256(b"valid fixture").digest()
                    )
                    is not None
                )

    asyncio.run(exercise())
