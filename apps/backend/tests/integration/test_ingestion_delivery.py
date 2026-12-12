import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A
from test_document_upload_api import inspector as inspector

from contextops.bootstrap.dispatcher import CeleryPublisher
from contextops.bootstrap.worker import JobReference, create_celery_app
from contextops.shared.config import DispatcherSettings, Settings, WorkerSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.jobs.application import Dispatcher, Failure
from contextops.shared.jobs.ingestion_postgres import PostgresIngestionJobs
from contextops.shared.jobs.outbox_postgres import PostgresOutbox

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.getenv("CONTEXTOPS_DELIVERY_INTEGRATION") != "1",
        reason="requires the isolated ingestion delivery harness",
    ),
]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@dataclass
class FixtureJob:
    id: UUID
    document: UUID
    version: UUID


@pytest.fixture
def seed(inspector):
    fixtures: list[FixtureJob] = []

    def create(owner=EMPLOYEE_A, *, max_attempts=3, reindex=False):
        job = FixtureJob(uuid4(), uuid4(), uuid4())
        fixtures.append(job)
        kind = "DOCUMENT_REINDEX" if reindex else "DOCUMENT_INGESTION"
        with inspector.transaction():
            inspector.execute(
                """
                INSERT INTO knowledge.documents (id, tenant_id, owner_user_id, name, visibility)
                VALUES (%s, %s, %s, 'Delivery fixture', 'PRIVATE')
                """,
                (job.document, owner.tenant_id, owner.user_id),
            )
            version_sql = """
                INSERT INTO knowledge.document_versions (
                    id, document_id, tenant_id, version_number, original_filename, storage_key,
                    content_type, file_size_bytes, checksum, ingestion_config, status
                ) VALUES (%s, %s, %s, %s, 'fixture.pdf', %s, 'application/pdf', 100, %s, '{}', %s)
            """
            if reindex:
                active = uuid4()
                inspector.execute(
                    version_sql,
                    (
                        active,
                        job.document,
                        owner.tenant_id,
                        1,
                        str(active),
                        bytes(32),
                        "READY",
                    ),
                )
                inspector.execute(
                    "UPDATE knowledge.documents SET active_version_id = %s WHERE id = %s",
                    (active, job.document),
                )
            inspector.execute(
                version_sql,
                (
                    job.version,
                    job.document,
                    owner.tenant_id,
                    2 if reindex else 1,
                    str(job.version),
                    bytes(32),
                    "PENDING",
                ),
            )
            inspector.execute(
                """
                INSERT INTO infra.jobs (
                    id, tenant_id, owner_user_id, job_type, queue_name, resource_id,
                    deduplication_key, max_attempts, available_at, correlation_id
                ) VALUES (%s, %s, %s, %s, 'ingestion', %s, %s, %s, now(), %s)
                """,
                (
                    job.id,
                    owner.tenant_id,
                    owner.user_id,
                    kind,
                    job.version,
                    f"{kind.lower().replace('_', '-')}:{job.version}:1",
                    max_attempts,
                    uuid4(),
                ),
            )
            inspector.execute(
                """
                INSERT INTO infra.outbox_events (
                    tenant_id, job_id, event_type, aggregate_type, aggregate_id, payload, available_at
                ) VALUES (%s, %s, 'job.requested', 'document_version', %s,
                          jsonb_build_object('schema_version', 1, 'job_id', %s::uuid), now())
                """,
                (owner.tenant_id, job.id, job.version, job.id),
            )
        return job

    yield create

    for job in fixtures:
        with inspector.transaction():
            inspector.execute(
                "DELETE FROM infra.outbox_events WHERE job_id = %s", (job.id,)
            )
            inspector.execute("DELETE FROM infra.jobs WHERE id = %s", (job.id,))
            inspector.execute(
                "UPDATE knowledge.documents SET active_version_id = NULL WHERE id = %s",
                (job.document,),
            )
            inspector.execute(
                "DELETE FROM knowledge.document_chunks WHERE document_id = %s",
                (job.document,),
            )
            inspector.execute(
                "DELETE FROM knowledge.document_versions WHERE document_id = %s",
                (job.document,),
            )
            inspector.execute(
                "DELETE FROM knowledge.documents WHERE id = %s", (job.document,)
            )


@pytest.fixture
async def resources(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_STORAGE_ROOT", str(tmp_path))
    dispatcher = DispatcherSettings.model_validate({})
    worker = WorkerSettings.model_validate({})
    engines = [
        create_database_engine(settings)
        for settings in (dispatcher, worker, Settings())
    ]
    outbox_uow, worker_uow, app_uow = [
        UnitOfWork(create_session_factory(engine)) for engine in engines
    ]
    app = create_celery_app(dispatcher)
    try:
        yield (
            PostgresOutbox(outbox_uow),
            PostgresIngestionJobs(worker_uow),
            app,
            app_uow,
            outbox_uow,
        )
    finally:
        app.close()
        for engine in engines:
            await engine.dispose()


def read_delivery(app) -> UUID:
    with app.connection_for_read() as connection, connection.channel() as channel:
        queue = app.amqp.queues["ingestion"](channel)
        message = queue.get(accept={"application/json"})
        assert message is not None
        args, kwargs, _ = message.payload
        assert not kwargs
        assert set(args[0]) == {"schema_version", "job_id"}
        job_id = JobReference.model_validate(args[0]).job_id
        message.ack()
        return job_id


def make_available(inspector, job_id: UUID) -> None:
    with inspector.transaction():
        inspector.execute(
            "UPDATE infra.jobs SET available_at = now() WHERE id = %s", (job_id,)
        )
        inspector.execute(
            "UPDATE infra.outbox_events SET available_at = now() WHERE job_id = %s",
            (job_id,),
        )


async def test_concurrent_dispatchers_claim_disjoint_bounded_batches(seed, resources):
    outbox, _, _, _, _ = resources
    jobs = {seed().id for _ in range(55)}
    left, right = await asyncio.gather(outbox.claim(), outbox.claim())
    assert len(left) <= 50 and len(right) <= 50
    assert {claim.job_id for claim in left}.isdisjoint(claim.job_id for claim in right)
    assert {claim.job_id for claim in (*left, *right)} == jobs


async def test_broker_failure_crash_republication_and_single_owner(
    seed, resources, inspector
):
    outbox, jobs, app, _, _ = resources
    target = seed()
    broken = create_celery_app(DispatcherSettings.model_validate({}))
    broken.conf.broker_url = "redis://127.0.0.1:1/1"
    try:
        await Dispatcher(outbox, CeleryPublisher(broken)).dispatch_batch(
            asyncio.Event()
        )
    finally:
        broken.close()
    assert inspector.execute(
        "SELECT status, last_error_code FROM infra.outbox_events WHERE job_id = %s",
        (target.id,),
    ).fetchone() == ("PENDING", "BROKER_PUBLICATION_UNCONFIRMED")
    assert await outbox.claim() == []
    make_available(inspector, target.id)
    publisher = CeleryPublisher(app)
    [original] = await outbox.claim()
    await publisher.publish(original.job_id)
    inspector.execute(
        "UPDATE infra.outbox_events SET lease_expires_at = now() - interval '1 second' WHERE job_id = %s",
        (target.id,),
    )
    [reclaimed] = await outbox.claim()
    assert reclaimed.token != original.token
    assert not await outbox.acknowledge(original)
    await publisher.publish(reclaimed.job_id)
    # Both broker messages arrive before the dispatcher acknowledges publication.
    first, second = await asyncio.gather(
        jobs.claim(read_delivery(app)), jobs.claim(read_delivery(app))
    )
    owned = [claim for claim in (first, second) if claim is not None]
    assert len(owned) == 1
    assert await outbox.acknowledge(reclaimed)
    assert inspector.execute(
        "SELECT status, attempt_count FROM infra.jobs WHERE id = %s", (target.id,)
    ).fetchone() == ("RUNNING", 1)
    assert await jobs.heartbeat(owned[0])
    assert not await jobs.complete(owned[0])
    # Simulate a completed activation with fixture SQL only.
    with inspector.transaction():
        inspector.execute(
            "UPDATE knowledge.document_versions SET status = 'READY' WHERE id = %s",
            (target.version,),
        )
        inspector.execute(
            "UPDATE knowledge.documents SET active_version_id = %s WHERE id = %s",
            (target.version, target.document),
        )
    assert await jobs.complete(owned[0])
    assert not await jobs.heartbeat(owned[0])


async def test_lost_delivery_reuses_slot_and_cancellation_fences_both_claims(
    seed, resources, inspector
):
    outbox, jobs, app, app_uow, _ = resources
    target = seed(owner=ADMIN_OTHER_TENANT)
    dispatcher = Dispatcher(outbox, CeleryPublisher(app))
    await dispatcher.dispatch_batch(asyncio.Event())
    assert read_delivery(app) == target.id  # Discard an acknowledged delivery.
    assert await outbox.claim(include_lost=True) == []
    inspector.execute(
        "UPDATE infra.outbox_events SET published_at = now() - interval '61 seconds' WHERE job_id = %s",
        (target.id,),
    )
    [replay] = await outbox.claim(include_lost=True)
    await CeleryPublisher(app).publish(replay.job_id)
    assert inspector.execute(
        "SELECT count(*) FROM infra.outbox_events WHERE job_id = %s", (target.id,)
    ).fetchone() == (1,)
    running = await jobs.claim(read_delivery(app))
    assert running is not None
    async with app_uow.authenticated(EMPLOYEE_A) as session:
        assert not await session.scalar(
            text("SELECT knowledge.soft_delete_document(:id)"), {"id": target.document}
        )
    async with app_uow.authenticated(ADMIN_OTHER_TENANT) as session:
        assert await session.scalar(
            text("SELECT knowledge.soft_delete_document(:id)"), {"id": target.document}
        )
        heartbeat = asyncio.create_task(jobs.heartbeat(running))
        acknowledge = asyncio.create_task(outbox.acknowledge(replay))
        done, _ = await asyncio.wait({heartbeat, acknowledge}, timeout=0.1)
        assert not done
    assert await asyncio.gather(heartbeat, acknowledge) == [False, False]
    assert not await jobs.complete(running)
    assert not await jobs.fail(running, Failure.TRANSIENT)
    assert await jobs.claim(target.id) is None
    assert inspector.execute(
        "SELECT status, claim_token FROM infra.jobs WHERE id = %s", (target.id,)
    ).fetchone() == ("CANCELLED", None)


async def test_recovery_fencing_retry_exhaustion_and_atomic_rollback(
    seed, resources, inspector
):
    _, jobs, _, _, dispatcher_uow = resources
    target = seed(max_attempts=2, reindex=True)
    first = await jobs.claim(target.id)
    assert first is not None
    inspector.execute(
        "UPDATE infra.jobs SET lease_expires_at = now() - interval '1 second' WHERE id = %s",
        (target.id,),
    )
    assert target.id in await jobs.expired(None)
    assert not await jobs.heartbeat(first)
    assert await jobs.recover(target.id)
    assert await jobs.claim(target.id) is None
    make_available(inspector, target.id)
    second = await jobs.claim(target.id)
    assert second is not None and second.token != first.token and second.attempt == 2
    assert not await jobs.heartbeat(first)
    assert not await jobs.fail(first, Failure.TRANSIENT)
    assert await jobs.fail(second, Failure.TRANSIENT)
    assert inspector.execute(
        "SELECT status, attempt_count FROM infra.jobs WHERE id = %s", (target.id,)
    ).fetchone() == ("FAILED", 2)
    assert inspector.execute(
        """
        SELECT old.status, latest.status FROM knowledge.documents AS d
        JOIN knowledge.document_versions AS old ON old.id = d.active_version_id
        JOIN knowledge.document_versions AS latest ON latest.document_id = d.id AND latest.id = %s
        WHERE d.id = %s
        """,
        (target.version, target.document),
    ).fetchone() == ("READY", "FAILED")
    assert await jobs.claim(target.id) is None

    rollback = seed()
    claim = await jobs.claim(rollback.id)
    assert claim is not None
    inspector.execute(
        """
        INSERT INTO infra.outbox_events (
            tenant_id, job_id, job_attempt, event_type, aggregate_type, aggregate_id, payload, available_at
        ) SELECT tenant_id, job_id, 1, event_type, aggregate_type, aggregate_id, payload, available_at
          FROM infra.outbox_events WHERE job_id = %s
        """,
        (rollback.id,),
    )
    with pytest.raises(DBAPIError, match="uq_ingestion_outbox_attempt"):
        await jobs.fail(claim, Failure.TRANSIENT)
    assert await jobs.heartbeat(claim)
    assert inspector.execute(
        "SELECT status FROM knowledge.document_versions WHERE id = %s",
        (rollback.version,),
    ).fetchone() == ("PROCESSING",)
    with pytest.raises(DBAPIError):
        async with dispatcher_uow.unscoped() as session:
            await session.execute(text("SELECT id FROM knowledge.documents"))
    with pytest.raises(DBAPIError):
        async with dispatcher_uow.unscoped() as session:
            await session.execute(text("UPDATE infra.jobs SET attempt_count = 0"))
