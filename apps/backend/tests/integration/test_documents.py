import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_database import (
    ADMIN_OTHER_TENANT,
    EMPLOYEE_A,
    EMPLOYEE_B,
    PRIVATE_A,
    database,
)
from test_database import pytestmark as database_mark

from contextops.modules.documents.domain import (
    DocumentStatus,
    NewDocument,
    NewDocumentVersion,
    VersionStatus,
    Visibility,
)
from contextops.modules.documents.models import DocumentRow, VersionRow
from contextops.modules.documents.postgres import (
    PostgresDocumentRepository,
    PostgresDocumentVersionRepository,
)
from contextops.shared.database import AuthorizationContext

pytestmark = database_mark
ADMIN = AuthorizationContext(EMPLOYEE_A.tenant_id, UUID(int=0x11))
COMPANY = UUID(int=0x101)
DELETED = UUID(int=0x104)
METADATA = text(
    "SELECT * FROM knowledge.list_document_version_metadata(:target, :limit, NULL)"
)


def test_document_mappings_match_flyway() -> None:
    async def exercise() -> None:
        async with database() as uow, uow.unscoped() as session:
            for table in (DocumentRow.__table__, VersionRow.__table__):
                columns = await session.execute(
                    text(
                        "SELECT attname, format_type(atttypid, atttypmod), attnotnull "
                        "FROM pg_attribute WHERE attrelid = CAST(:table AS regclass) "
                        "AND attnum > 0 AND NOT attisdropped"
                    ),
                    {"table": table.fullname},
                )
                dialect = session.get_bind().dialect
                assert set(columns) == {
                    (
                        column.name,
                        column.type.compile(dialect=dialect)
                        .lower()
                        .replace("varchar", "character varying"),
                        not column.nullable,
                    )
                    for column in table.columns
                }
                constraints = await session.scalars(
                    text(
                        "SELECT conname FROM pg_constraint WHERE conrelid = CAST(:table AS regclass)"
                    ),
                    {"table": table.fullname},
                )
                assert set(constraints) == {
                    constraint.name for constraint in table.constraints
                }

    asyncio.run(exercise())


def test_create_commit_rollback_and_version_constraints() -> None:
    async def exercise() -> None:
        draft = NewDocument(uuid4(), "Repository fixture", Visibility.PRIVATE)
        version = NewDocumentVersion(
            uuid4(), draft.id, 1, "fixture.pdf", 100, bytes(32)
        )
        async with database() as uow:
            async with uow.authenticated(EMPLOYEE_A) as session:
                assert (
                    await session.scalar(text("SELECT current_user"))
                    == "contextops_app"
                )
                created = await PostgresDocumentRepository(session).create(draft)
                staged = await PostgresDocumentVersionRepository(session).create(
                    version, {}
                )
                assert created.owner_user_id == EMPLOYEE_A.user_id
                assert staged.status is VersionStatus.PENDING
            async with uow.authenticated(EMPLOYEE_A) as session:
                assert (
                    await PostgresDocumentRepository(session).get(draft.id) == created
                )
                versions = PostgresDocumentVersionRepository(session)
                history = await versions.list(draft.id, limit=10)
                assert [(item.id, item.status, item.is_active) for item in history] == [
                    (staged.id, VersionStatus.PENDING, False)
                ]
                assert await versions.get_active(draft.id) is None
            rolled_back = NewDocument(uuid4(), "Rollback fixture", Visibility.PRIVATE)
            with pytest.raises(RuntimeError, match="fixture rollback"):
                async with uow.authenticated(EMPLOYEE_A) as session:
                    await PostgresDocumentRepository(session).create(rolled_back)
                    await PostgresDocumentVersionRepository(session).create(
                        NewDocumentVersion(
                            uuid4(), rolled_back.id, 1, "fixture.pdf", 100, bytes(32)
                        ),
                        {},
                    )
                    raise RuntimeError("fixture rollback")
            async with uow.authenticated(EMPLOYEE_A) as session:
                assert (
                    await PostgresDocumentRepository(session).get(rolled_back.id)
                    is None
                )
            with pytest.raises(
                IntegrityError, match="uq_document_versions_active_ingestion"
            ):
                async with uow.authenticated(EMPLOYEE_A) as session:
                    await PostgresDocumentVersionRepository(session).create(
                        NewDocumentVersion(
                            uuid4(), draft.id, 2, "fixture.pdf", 100, bytes(32)
                        ),
                        {},
                    )
            with pytest.raises(IntegrityError, match="uq_document_versions_number"):
                async with uow.authenticated(ADMIN) as session:
                    await PostgresDocumentVersionRepository(session).create(
                        NewDocumentVersion(
                            uuid4(), COMPANY, 1, "fixture.pdf", 100, bytes(32)
                        ),
                        {},
                    )

    asyncio.run(exercise())


def test_scope_management_listing_and_active_versions() -> None:
    async def exercise() -> None:
        company = NewDocument(uuid4(), "Company repository fixture", Visibility.COMPANY)
        async with database() as uow:
            async with uow.authenticated(ADMIN) as session:
                documents = PostgresDocumentRepository(session)
                versions = PostgresDocumentVersionRepository(session)
                assert await documents.get(PRIVATE_A) is None
                assert await versions.list(PRIVATE_A, limit=10) == []
                with pytest.raises(PermissionError):
                    await versions.create(
                        NewDocumentVersion(
                            uuid4(), PRIVATE_A, 4, "fixture.pdf", 1, bytes(32)
                        ),
                        {},
                    )
                await documents.create(company)
                await versions.create(
                    NewDocumentVersion(
                        uuid4(), company.id, 1, "fixture.pdf", 1, bytes(32)
                    ),
                    {},
                )
                assert len(await versions.list(company.id, limit=10)) == 1
            async with uow.authenticated(EMPLOYEE_A) as session:
                documents = PostgresDocumentRepository(session)
                versions = PostgresDocumentVersionRepository(session)
                document = await documents.get(company.id)
                assert document is not None
                history = await versions.list(company.id, limit=10)
                assert len(history) == 1 and not history[0].is_active
                assert document.effective_status(history[0]) is DocumentStatus.PENDING
                assert not await session.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM knowledge.document_versions WHERE id = :id)"
                    ),
                    {"id": history[0].id},
                )
                projection = await session.execute(
                    METADATA, {"target": company.id, "limit": 1}
                )
                assert set(projection.keys()) == {
                    "id",
                    "tenant_id",
                    "document_id",
                    "version_number",
                    "status",
                    "is_active",
                    "page_count",
                    "chunk_count",
                    "embedding_model",
                    "error_code",
                    "created_at",
                    "indexed_at",
                }
                assert projection.one().id == history[0].id
                assert await documents.get(DELETED) is None
                assert await versions.get_active(DELETED) is None
                assert await versions.list(DELETED, limit=10) == []
                assert await versions.get_active(company.id) is None
                active = await versions.get_active(COMPANY)
                assert active is not None and active.version_number == 1
                company_history = await versions.list(COMPANY, limit=1)
                assert [(item.id, item.is_active) for item in company_history] == [
                    (active.id, True)
                ]
                active = await versions.get_active(PRIVATE_A)
                assert active is not None and active.version_number == 1
                page = await versions.list(PRIVATE_A, limit=2)
                assert [item.version_number for item in page] == [3, 2]
                assert not any(item.is_active for item in page)
                older = await versions.list(PRIVATE_A, limit=2, before=2)
                assert [(item.id, item.is_active) for item in older] == [
                    (active.id, True)
                ]
                assert not await session.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM knowledge.document_chunks "
                        "WHERE document_id = :document AND document_version_id <> :active)"
                    ),
                    {"document": PRIVATE_A, "active": active.id},
                )
                first = (await documents.list(limit=1, visibility=Visibility.COMPANY))[
                    0
                ]
                second = await documents.list(
                    limit=1,
                    visibility=Visibility.COMPANY,
                    before=(first.created_at, first.id),
                )
                assert second and second[0].id != first.id
                with pytest.raises(PermissionError):
                    await documents.create(
                        NewDocument(uuid4(), "Denied", Visibility.COMPANY)
                    )
                with pytest.raises(PermissionError):
                    await versions.create(
                        NewDocumentVersion(
                            uuid4(), COMPANY, 2, "fixture.pdf", 1, bytes(32)
                        ),
                        {},
                    )
            async with uow.authenticated(ADMIN_OTHER_TENANT) as session:
                assert await PostgresDocumentRepository(session).get(company.id) is None
                assert (
                    await PostgresDocumentVersionRepository(session).get_active(COMPANY)
                    is None
                )
            async with uow.unscoped() as session:
                assert await PostgresDocumentRepository(session).list(limit=10) == []
                with pytest.raises(PermissionError):
                    await PostgresDocumentRepository(session).create(company)

    asyncio.run(exercise())


def test_metadata_projection_fails_closed_independently_of_the_repository() -> None:
    async def exercise() -> None:
        async with database() as uow:
            for actor, target in (
                (ADMIN, PRIVATE_A),
                (EMPLOYEE_B, PRIVATE_A),
                (EMPLOYEE_A, DELETED),
                (ADMIN_OTHER_TENANT, COMPANY),
            ):
                async with uow.authenticated(actor) as session:
                    assert (
                        await session.execute(METADATA, {"target": target, "limit": 10})
                    ).all() == []
            async with uow.unscoped() as session:
                params = {"target": COMPANY, "limit": 10}
                assert (await session.execute(METADATA, params)).all() == []
                await session.execute(
                    text(
                        "SELECT set_config('app.tenant_id', :tenant, true), "
                        "set_config('app.user_id', :inactive, true)"
                    ),
                    {
                        "tenant": str(EMPLOYEE_A.tenant_id),
                        "inactive": str(UUID(int=0x13)),
                    },
                )
                assert (await session.execute(METADATA, params)).all() == []
            async with uow.authenticated(EMPLOYEE_A) as session:
                for limit in (None, 0, 102):
                    assert (
                        await session.execute(
                            METADATA, {"target": COMPANY, "limit": limit}
                        )
                    ).all() == []

    asyncio.run(exercise())
