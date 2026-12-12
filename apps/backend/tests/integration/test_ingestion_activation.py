import asyncio
import os
import sys
from hashlib import sha256
from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from sqlalchemy import text
from test_auth_api import csrf_headers, login, seed_user
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B
from test_document_upload_api import client_for, upload
from test_ingestion_delivery import anyio_backend as anyio_backend
from test_ingestion_delivery import inspector as inspector
from test_ingestion_delivery import pytestmark as pytestmark
from test_ingestion_delivery import resources as resources
from test_ingestion_delivery import seed as seed

from contextops.bootstrap.dispatcher import CeleryPublisher
from contextops.bootstrap.ingestion import (
    READINESS_KEY,
    readiness_client,
    run_worker_background,
)
from contextops.modules.documents.bge_embedding import BGE_MODEL
from contextops.modules.documents.chunking import Chunk, DocumentChunker
from contextops.modules.documents.ingestion import (
    CHUNKING_VERSION,
    PARSER_VERSION,
    ActivationState,
    ActivationUncertain,
    IngestDocument,
    StagedChunk,
)
from contextops.modules.documents.ingestion_postgres import PostgresIngestionIndex
from contextops.modules.documents.parsed_document import ParsedDocument
from contextops.modules.documents.storage import (
    PdfErrorCode,
    PdfValidationError,
    source_key,
)
from contextops.shared.config import WorkerSettings
from contextops.shared.database import (
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.jobs import application as jobs_application
from contextops.shared.jobs.application import Failure, IngestionClaim
from contextops.shared.jobs.ingestion_postgres import PostgresIngestionJobs


def staged(position=0):
    content = "Synthetic indexing fixture"
    chunk = Chunk(
        position,
        content,
        ("Warehouse",),
        "Warehouse",
        (1,),
        (0,),
        3,
        sha256(content.encode()).digest(),
        f"Warehouse\n\n{content}",
        6,
    )
    return StagedChunk(chunk, (1.0,) + (0.0,) * 383)


@pytest.fixture
async def indexing(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_STORAGE_ROOT", str(tmp_path))
    settings = WorkerSettings.model_validate({})
    engine = create_database_engine(settings)
    uow = UnitOfWork(create_session_factory(engine))
    jobs = PostgresIngestionJobs(uow)
    try:
        yield uow, jobs, PostgresIngestionIndex(uow, jobs)
    finally:
        await engine.dispose()


async def test_staged_visibility_rollback_and_atomic_reindex(
    seed, inspector, resources, indexing, monkeypatch
):
    target = seed(reindex=True)
    _, _, _, app, _ = resources
    _, jobs, index = indexing
    original = inspector.execute(
        "SELECT active_version_id FROM knowledge.documents WHERE id = %s",
        (target.document,),
    ).fetchone()[0]
    claim = await jobs.claim(target.id)
    assert claim is not None
    source = await index.prepare(claim)
    assert source is not None and source.owner_id == EMPLOYEE_A.user_id
    assert await index.stage(claim, [staged()])
    query = text(
        "SELECT position FROM knowledge.document_chunks WHERE document_version_id=:id"
    )
    async with app.authenticated(EMPLOYEE_A) as session:
        assert (await session.execute(query, {"id": target.version})).all() == []
    with pytest.raises(ValueError, match="Incomplete ingestion staging"):
        await index.activate(claim, 1, 2, BGE_MODEL)
    # Force a lost fence after the version, pointer and audit writes.
    with monkeypatch.context() as changed:
        changed.setattr(jobs, "complete_locked", AsyncMock(return_value=False))
        assert not await index.activate(claim, 1, 1, BGE_MODEL)
    assert inspector.execute(
        "SELECT count(*) FROM audit.events WHERE resource_id=%s", (target.version,)
    ).fetchone() == (0,)
    assert await index.reconcile(claim, source) is ActivationState.RUNNING
    assert inspector.execute(
        "SELECT active_version_id FROM knowledge.documents WHERE id = %s",
        (target.document,),
    ).fetchone() == (original,)
    assert await index.activate(claim, 1, 1, BGE_MODEL)
    assert await index.reconcile(claim, source) is ActivationState.COMMITTED
    assert await jobs.claim(target.id) is None
    assert not await index.stage(claim, [staged(1)])
    assert inspector.execute(
        "SELECT status FROM knowledge.document_versions WHERE document_id=%s ORDER BY version_number",
        (target.document,),
    ).fetchall() == [("SUPERSEDED",), ("READY",)]
    async with app.authenticated(EMPLOYEE_A) as session:
        assert (await session.execute(query, {"id": target.version})).all() == [(0,)]
    for caller in (EMPLOYEE_B, ADMIN_OTHER_TENANT):
        async with app.authenticated(caller) as session:
            assert (await session.execute(query, {"id": target.version})).all() == []
    assert inspector.execute(
        "SELECT count(*) FROM audit.events WHERE resource_id=%s AND event_type='document.ingestion_activated'",
        (target.version,),
    ).fetchone() == (1,)
    inspector.execute(
        "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s",
        (target.document,),
    )
    async with app.authenticated(EMPLOYEE_A) as session:
        assert (await session.execute(query, {"id": target.version})).all() == []


@pytest.mark.parametrize("slow_step", ["parse", "embed"])
async def test_heartbeat_renews_without_idle_transactions(
    seed, inspector, indexing, monkeypatch, slow_step
):
    target = seed()
    _, jobs, index = indexing
    monkeypatch.setattr(jobs_application, "HEARTBEAT_SECONDS", 0.05)
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause():
        entered.set()
        await release.wait()

    async def parse(*args, **kwargs):
        if slow_step == "parse":
            await pause()
        return ParsedDocument(1, ())

    row = staged()

    async def embed(_):
        if slow_step == "embed":
            await pause()
        return [row.vector]

    chunker = Mock(spec=DocumentChunker)
    chunker.chunk.return_value = (row.chunk,)
    worker = IngestDocument(
        jobs,
        index,
        Mock(parse=parse),
        chunker,
        Mock(identity=BGE_MODEL, embed_documents=embed),
    )
    running = asyncio.create_task(worker.run(target.id))
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            query = "SELECT lease_expires_at FROM infra.jobs WHERE id=%s"
            first_lease = inspector.execute(query, (target.id,)).fetchone()[0]
            while inspector.execute(query, (target.id,)).fetchone()[0] <= first_lease:
                await asyncio.sleep(0.01)
            assert inspector.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE usename='contextops_worker' AND state='idle in transaction'"
            ).fetchone() == (0,)
    finally:
        release.set()
        assert await asyncio.wait_for(running, timeout=5)


async def test_partial_retry_and_stale_fence(seed, inspector, indexing):
    target = seed(reindex=True, max_attempts=2)
    _, jobs, index = indexing
    claim = await jobs.claim(target.id)
    assert claim is not None and await index.stage(claim, [staged()])
    assert await jobs.fail(claim, Failure.TRANSIENT)
    assert inspector.execute(
        "SELECT count(*) FROM knowledge.document_chunks WHERE document_version_id=%s",
        (target.version,),
    ).fetchone() == (0,)
    inspector.execute(
        "UPDATE infra.jobs SET available_at=now() WHERE id=%s", (target.id,)
    )
    retry = await jobs.claim(target.id)
    assert retry is not None and retry.attempt == 2
    assert not await index.stage(claim, [staged()])
    assert await index.stage(retry, [staged()])
    inspector.execute(
        "UPDATE infra.jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
        (target.id,),
    )
    assert not await index.activate(retry, 1, 1, BGE_MODEL)
    assert await jobs.recover(target.id)
    assert inspector.execute(
        "SELECT status FROM knowledge.document_versions WHERE document_id=%s ORDER BY version_number",
        (target.document,),
    ).fetchall() == [("READY",), ("FAILED",)]
    assert inspector.execute(
        "SELECT count(*) FROM knowledge.document_chunks WHERE document_version_id=%s",
        (target.version,),
    ).fetchone() == (0,)


async def test_background_recovers_claim_after_worker_process_dies(
    seed, inspector, indexing
):
    target = seed()
    _, jobs, index = indexing
    child = """
import asyncio
from uuid import UUID
import sys
from contextops.bootstrap.worker import WorkerRuntime
from contextops.shared.config import WorkerSettings
from contextops.shared.jobs.ingestion_postgres import PostgresIngestionJobs

runtime = WorkerRuntime(WorkerSettings.model_validate({}))
runtime.start()
claim = runtime.run(PostgresIngestionJobs(runtime.unit_of_work).claim(UUID(sys.argv[1])))
assert claim is not None
print("claimed", flush=True)
runtime.run(asyncio.sleep(60))
"""
    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        child,
        str(target.id),
        stdout=asyncio.subprocess.PIPE,
        env=worker_environment(),
    )
    try:
        assert (
            await asyncio.wait_for(worker.stdout.readline(), timeout=15) == b"claimed\n"
        )
    finally:
        if worker.returncode is None:
            worker.kill()
        await worker.wait()
    token, correlation = inspector.execute(
        "SELECT claim_token, correlation_id FROM infra.jobs WHERE id=%s AND status='RUNNING'",
        (target.id,),
    ).fetchone()
    stale = IngestionClaim(target.id, target.version, 1, 1, token, correlation)
    # Move only this fixture lease past the clock so recovery needs one scan.
    inspector.execute(
        "UPDATE infra.jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
        (target.id,),
    )
    stop = asyncio.Event()
    recovery = asyncio.create_task(
        run_worker_background(WorkerSettings.model_validate({}), stop)
    )
    try:
        async with asyncio.timeout(5):
            while inspector.execute(
                "SELECT status FROM infra.jobs WHERE id=%s", (target.id,)
            ).fetchone() != ("RETRY_WAIT",):
                await asyncio.sleep(0.025)
    finally:
        stop.set()
        await recovery
        async with readiness_client(WorkerSettings.model_validate({})) as broker:
            await broker.delete(READINESS_KEY)
    assert inspector.execute(
        "SELECT job_attempt FROM infra.outbox_events WHERE job_id=%s ORDER BY job_attempt",
        (target.id,),
    ).fetchall() == [(0,), (1,)]
    assert not await jobs.heartbeat(stale)
    assert not await index.stage(stale, [staged()])


def worker_environment():
    return {
        key: value
        for key, value in os.environ.items()
        if not key.endswith("_PASSWORD") or key == "CONTEXTOPS_WORKER_PASSWORD"
    }


async def test_worker_reconciles_uncertain_commit(
    seed, inspector, indexing, monkeypatch
):
    target = seed()
    _, jobs, index = indexing
    activate = index.activate

    async def lose_commit_response(*args):
        assert await activate(*args)
        raise ActivationUncertain

    monkeypatch.setattr(index, "activate", lose_commit_response)
    row = staged()
    parser = Mock(parse=AsyncMock(return_value=ParsedDocument(1, ())))
    chunker = Mock(spec=DocumentChunker)
    chunker.chunk.return_value = (row.chunk,)
    embedder = Mock(
        identity=BGE_MODEL, embed_documents=AsyncMock(return_value=[row.vector])
    )
    worker = IngestDocument(jobs, index, parser, chunker, embedder)
    assert await worker.run(target.id)
    assert not await worker.run(target.id)
    embedder.embed_documents.assert_awaited_once_with([row.chunk.embedding_input])
    assert inspector.execute(
        "SELECT status, attempt_count, claim_token FROM infra.jobs WHERE id=%s",
        (target.id,),
    ).fetchone() == ("SUCCEEDED", 1, None)


async def test_invalid_input_is_terminal(seed, inspector, indexing):
    target = seed()
    _, jobs, index = indexing
    parser = Mock(
        parse=AsyncMock(side_effect=PdfValidationError(PdfErrorCode.SOURCE_MISMATCH))
    )
    worker = IngestDocument(jobs, index, parser, Mock(), Mock())
    assert not await worker.run(target.id)
    assert inspector.execute(
        "SELECT status, attempt_count, last_error_code FROM infra.jobs WHERE id=%s",
        (target.id,),
    ).fetchone() == ("FAILED", 1, PdfErrorCode.SOURCE_MISMATCH.value)


@pytest.mark.parametrize("interruption", ["cancel", "delete", "deactivate"])
async def test_interruption_fences_staging_and_activation(
    interruption, seed, inspector, indexing
):
    target = seed()
    _, jobs, index = indexing
    claim = await jobs.claim(target.id)
    assert claim is not None and await index.stage(claim, [staged()])
    if interruption == "cancel":
        inspector.execute(
            "UPDATE infra.jobs SET status='CANCELLED', claim_token=NULL, lease_expires_at=NULL "
            "WHERE id=%s",
            (target.id,),
        )
    elif interruption == "delete":
        inspector.execute(
            "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s",
            (target.document,),
        )
    else:
        inspector.execute(
            "UPDATE identity.users SET status='INACTIVE' WHERE id=%s",
            (EMPLOYEE_A.user_id,),
        )
    try:
        assert not await jobs.heartbeat(claim)
        assert not await index.stage(claim, [staged(1)])
        assert not await index.activate(claim, 1, 1, BGE_MODEL)
        assert inspector.execute(
            "SELECT active_version_id FROM knowledge.documents WHERE id=%s",
            (target.document,),
        ).fetchone() == (None,)
    finally:
        if interruption == "deactivate":
            inspector.execute(
                "UPDATE identity.users SET status='ACTIVE' WHERE id=%s",
                (EMPLOYEE_A.user_id,),
            )


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_INGESTION_TEST_MODELS"),
    reason="requires approved local models",
)
async def test_real_upload_to_ready(tmp_path, monkeypatch, inspector, resources):
    def submit():
        source = Path(__file__).resolve().parents[1] / "unit" / "test_docling_parser.py"
        pdf = run_path(str(source))["fixture_pdf"]()
        owner = seed_user()
        with client_for(tmp_path) as client:
            login(client, owner.email)
            response = upload(client, csrf_headers(client), payload=pdf)
            assert response.status_code == 202, response.text
            return (
                owner.tenant_id,
                pdf,
                UUID(response.json()["id"]),
                UUID(response.json()["latest_version_id"]),
            )

    tenant, pdf, document, version = await asyncio.to_thread(submit)
    job_id = inspector.execute(
        "SELECT id FROM infra.jobs WHERE resource_id=%s", (version,)
    ).fetchone()[0]
    monkeypatch.setenv(
        "INGESTION_MODELS_ROOT", os.environ["CONTEXTOPS_INGESTION_TEST_MODELS"]
    )
    monkeypatch.setenv("INGESTION_ENABLED", "true")
    settings = WorkerSettings.model_validate({})
    _, _, celery, _, _ = resources
    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "contextops.bootstrap.worker",
        env=worker_environment(),
    )
    try:
        async with readiness_client(settings) as broker, asyncio.timeout(30):
            while not await broker.exists(READINESS_KEY):
                assert worker.returncode is None, (
                    "Ingestion worker exited before readiness"
                )
                await asyncio.sleep(0.25)
        publisher = CeleryPublisher(celery)
        await publisher.publish(job_id)
        await publisher.publish(job_id)
        async with asyncio.timeout(180):
            while True:
                job = inspector.execute(
                    "SELECT status, last_error_code, attempt_count FROM infra.jobs WHERE id=%s",
                    (job_id,),
                ).fetchone()
                if job[0] not in ("PENDING", "RUNNING"):
                    break
                assert worker.returncode is None, (
                    "Ingestion worker exited while processing"
                )
                await asyncio.sleep(0.25)
        assert job == ("SUCCEEDED", None, 1)
    finally:
        if worker.returncode is None:
            worker.terminate()
            try:
                await asyncio.wait_for(worker.wait(), timeout=20)
            except TimeoutError:
                worker.kill()
                await worker.wait()
    assert worker.returncode == 0
    async with readiness_client(settings) as broker, asyncio.timeout(20):
        while await broker.exists(READINESS_KEY):
            await asyncio.sleep(0.25)
    assert inspector.execute(
        "SELECT active_version_id FROM knowledge.documents WHERE id=%s",
        (document,),
    ).fetchone() == (version,)
    status, count, dimensions, revision = inspector.execute(
        "SELECT status, chunk_count, embedding_dimensions, embedding_model_revision "
        "FROM knowledge.document_versions WHERE id=%s",
        (version,),
    ).fetchone()
    assert (status, dimensions, revision) == ("READY", 384, BGE_MODEL.revision)
    assert count > 0
    key = source_key(tenant, document, version)
    assert (tmp_path / key).read_bytes() == pdf
    size, digest, stored_key, pages, parser_version, chunking_version, indexed = (
        inspector.execute(
            "SELECT file_size_bytes, checksum, storage_key, page_count, parser_version, "
            "chunking_version, indexed_at FROM knowledge.document_versions WHERE id=%s",
            (version,),
        ).fetchone()
    )
    assert (size, digest, stored_key) == (len(pdf), sha256(pdf).digest(), key)
    assert pages > 0 and indexed is not None
    assert (parser_version, chunking_version) == (PARSER_VERSION, CHUNKING_VERSION)
    chunks = inspector.execute(
        "SELECT position, vector_dims(embedding), embedding::real[], page_references "
        "FROM knowledge.document_chunks "
        "WHERE document_version_id=%s ORDER BY position",
        (version,),
    ).fetchall()
    assert [(position, dimensions) for position, dimensions, _, _ in chunks] == [
        (position, 384) for position in range(count)
    ]
    for _, _, vector, references in chunks:
        assert all(map(isfinite, vector))
        assert hypot(*vector) == pytest.approx(1, abs=1e-5)
        assert all(1 <= page <= pages for page in references)
