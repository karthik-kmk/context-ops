import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from celery.contrib.testing.worker import start_worker
from sqlalchemy import text
from test_auth_api import csrf_headers, login, seed_user
from test_chat_api import create, message
from test_database import ADMIN_OTHER_TENANT
from test_database import database as app_database
from test_database import pytestmark as database_mark
from test_document_upload_api import client_for
from test_document_upload_api import inspector as inspector
from test_employee_dispatch import seed_work, wait_for_blocker
from test_vector_retrieval_pg import corpus as corpus

from contextops.bootstrap.dispatcher import CeleryPublisher
from contextops.bootstrap.interactive import register
from contextops.bootstrap.worker import KNOWLEDGE_TASK, create_celery_app
from contextops.modules.agent import execution_api
from contextops.modules.agent.conversation import ConversationalAnswer, QueryResolver
from contextops.modules.agent.execution import KnowledgeWorker
from contextops.modules.agent.execution_api import detail
from contextops.modules.agent.postgres import PostgresChatRepository
from contextops.modules.identity.auth import AuthError
from contextops.modules.retrieval.answer import AnswerQuestion
from contextops.modules.retrieval.domain import RetrievalMode, RetrievalQuery
from contextops.modules.retrieval.evidence import (
    EvidenceItem,
    EvidenceKind,
    EvidenceResult,
)
from contextops.modules.retrieval.postgres import PostgresEvidenceRevalidator
from contextops.modules.retrieval.prompt import PromptBuilder
from contextops.shared.config import DispatcherSettings, WorkerSettings
from contextops.shared.database import (
    AuthorizationContext,
    UnitOfWork,
    create_database_engine,
    create_session_factory,
)
from contextops.shared.jobs.application import Dispatcher
from contextops.shared.jobs.outbox_postgres import PostgresOutbox
from contextops.shared.llm.exceptions import LLMTimeout
from contextops.shared.llm.fake import FakeProvider
from contextops.shared.llm.schemas import LLMResponse

pytestmark = database_mark


@asynccontextmanager
async def database(settings):
    engine = create_database_engine(settings)
    try:
        yield UnitOfWork(create_session_factory(engine))
    finally:
        await engine.dispose()


@pytest.fixture
def chat(tmp_path, inspector):
    user = seed_user()
    with client_for(tmp_path, "198.51.100." + str(100 + user.id.int % 120)) as client:
        login(client, user.email)
        headers = csrf_headers(client)
        path = create(client, headers)
        result = client.post(path + "/messages", headers=headers, json=message())
        assert result.status_code == 202, result.text
        id = UUID(result.json()["execution_id"])
        job = inspector.execute(
            "SELECT id FROM infra.jobs WHERE resource_id=%s", (id,)
        ).fetchone()[0]
        yield client, headers, path, result.headers["location"], job, user
        inspector.execute(
            "DELETE FROM agent.message_citations WHERE user_id=%s", (user.id,)
        )


def test_delivery(corpus, chat, inspector):
    client, h, path, url, job, user = chat
    doc, version, chunk = corpus
    edition = version(doc())
    key = chunk(edition)

    async def exercise():
        settings = DispatcherSettings.model_validate({})
        async with (
            database(settings) as outbox,
            database(WorkerSettings(document_storage_root="/tmp/fixture")) as uow,
        ):
            scope = AuthorizationContext(user.tenant_id, user.id)
            validator = PostgresEvidenceRevalidator(uow)
            current = await validator.current(RetrievalQuery("fixture"), scope, (key,))
            item = EvidenceItem(current[key], EvidenceKind.ANCHOR, key)
            evidence = EvidenceResult((item,), "", 0, RetrievalMode.HYBRID, (), False)
            search = Mock(execute=AsyncMock(return_value=evidence))
            model = FakeProvider(
                LLMResponse(
                    text=json.dumps(
                        dict(
                            answer_status="ANSWERED",
                            answer=f"Fact [{item.evidence_id}]",
                            citations=[item.evidence_id],
                        )
                    )
                )
            )
            builder = PromptBuilder()
            answer = ConversationalAnswer(
                uow,
                b"test",
                QueryResolver(model, search, builder),
                AnswerQuestion(search, builder, model, validator),
            )
            worker = KnowledgeWorker(uow, answer)
            async with uow.authenticated(ADMIN_OTHER_TENANT) as session:
                with pytest.raises(AuthError) as exc:
                    await detail(session, UUID(url.split("/")[-1]))
                assert exc.value.status == 404
            with create_celery_app(settings) as app:
                register(app, worker, asyncio.get_running_loop())
                publisher = CeleryPublisher(app, KNOWLEDGE_TASK)
                dispatcher = Dispatcher(
                    PostgresOutbox(outbox, "interactive"), publisher
                )
                stop = asyncio.Event()

                async def gated():
                    stop.set()
                    return False

                await dispatcher.run(stop, ready=gated)
                assert inspector.execute(
                    "SELECT status FROM infra.outbox_events WHERE job_id=%s", (job,)
                ).fetchone() == ("PENDING",)
                await dispatcher.dispatch_batch(asyncio.Event())
                assert inspector.execute(
                    "SELECT status FROM infra.outbox_events WHERE job_id=%s", (job,)
                ).fetchone() == ("PUBLISHED",)
                await publisher.publish(job)

                def consume():
                    with start_worker(
                        app,
                        pool="solo",
                        queues=["interactive"],
                        perform_ping_check=False,
                        shutdown_timeout=12,
                    ):
                        for _ in range(100):
                            if client.get(url).json()["status"] == "COMPLETED":
                                return
                            time.sleep(0.1)
                        pytest.fail(str(client.get(url).json()))

                await asyncio.to_thread(consume)
                await worker.run(job)
                search.execute.assert_awaited_once()

    asyncio.run(exercise())
    history = client.get(path + "/messages").json()["items"]
    assert len(history) == 2 and history[1]["citations"][0]["chunk_id"] == str(key)
    assert client.post(url + "/cancel", headers=h).status_code == 200
    stream = client.get(url + "/events")
    assert stream.status_code == 200 and stream.headers["x-accel-buffering"] == "no"
    frames = stream.text.strip().split("\n\n")
    assert [f.splitlines()[1] for f in frames] == [
        "event: " + s
        for s in (
            "execution.queued",
            "execution.started",
            "retrieval.completed",
            "message.completed",
            "execution.completed",
        )
    ]
    token = frames[2].splitlines()[0][4:]
    assert (
        client.get(url + "/events", headers={"Last-Event-ID": token})
        .text.strip()
        .split("\n\n")
        == frames[3:]
    )
    assert (
        client.get(url + "/events", headers={"Last-Event-ID": token + "x"}).status_code
        == 400
    )
    assert "Fact" not in stream.text and str(key) not in stream.text
    inspector.execute(
        "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s", (edition[0],)
    )
    assert not client.get(path + "/messages").json()["items"][-1]["citations"]


@pytest.mark.parametrize("delete", [False, True])
def test_race(chat, inspector, delete):
    c, h, path, url, job, user = chat

    async def exercise():
        async with database(
            WorkerSettings(document_storage_root="/tmp/fixture")
        ) as uow:
            started = asyncio.Event()
            resume = asyncio.Event()

            async def generate(*args, **kwargs):
                started.set()
                await resume.wait()
                return Mock(answer="late", answer_status="ANSWERED", citations=())

            worker = KnowledgeWorker(uow, Mock(execute=generate, cursor_key=b"test"))
            task = asyncio.create_task(worker.run(job))
            await asyncio.wait_for(started.wait(), 3)
            assert await worker.claim(job) is None
            if delete:
                assert c.delete(path).status_code == 403
                assert c.delete(path, headers=h).status_code == 204
                assert (
                    c.get(path).status_code
                    == c.get(url).status_code
                    == c.get(url + "/events").status_code
                    == 404
                )
            else:
                assert c.post(url + "/cancel").status_code == 403
                response = c.post(url + "/cancel", headers=h)
                assert response.status_code == 202, response.text
                assert c.post(url + "/cancel", headers=h).status_code == 200
                assert "execution.cancelled" in c.get(url + "/events").text
            resume.set()
            await task
            assert inspector.execute(
                "SELECT status FROM infra.jobs WHERE id=%s", (job,)
            ).fetchone() == ("CANCELLED",)
            assert inspector.execute(
                "SELECT count(*) FROM agent.messages WHERE user_id=%s", (user.id,)
            ).fetchone() == (1,)

    asyncio.run(exercise())


@pytest.mark.parametrize("delete", [False, True])
def test_finalization_wins(chat, inspector, monkeypatch, delete):
    client, headers, path, url, job, user = chat
    original = PostgresChatRepository.append_assistant

    async def exercise():
        async with database(
            WorkerSettings(document_storage_root="/tmp/fixture")
        ) as uow:
            entered = asyncio.get_running_loop().create_future()
            resume = asyncio.Event()

            async def paused(repo, *args, **kwargs):
                message = await original(repo, *args, **kwargs)
                entered.set_result(
                    await repo.session.scalar(text("SELECT pg_backend_pid()"))
                )
                await resume.wait()
                return message

            monkeypatch.setattr(PostgresChatRepository, "append_assistant", paused)
            worker = KnowledgeWorker(uow, Mock(cursor_key=b"test"))
            claim = await worker.claim(job)
            answer = Mock(
                answer="Insufficient evidence.",
                answer_status="INSUFFICIENT_EVIDENCE",
                citations=(),
            )
            publication = asyncio.create_task(worker.finish(claim, answer))
            pid = await asyncio.wait_for(entered, 4)
            mutation = asyncio.create_task(
                asyncio.to_thread(
                    client.delete if delete else client.post,
                    path if delete else url + "/cancel",
                    headers=headers,
                )
            )
            try:
                await wait_for_blocker(uow, pid)
                assert inspector.execute(
                    "SELECT count(*) FROM agent.messages WHERE user_id=%s AND role='ASSISTANT'",
                    (user.id,),
                ).fetchone() == (0,)
            finally:
                resume.set()
            await publication
            result = await mutation
            if delete:
                assert result.status_code == 204 and client.get(url).status_code == 404
            else:
                assert (
                    result.status_code == 200 and result.json()["status"] == "COMPLETED"
                )
            assert inspector.execute(
                """
                SELECT count(*) FROM agent.execution_events WHERE user_id=%s
                  AND event_type IN ('execution.completed','execution.failed','execution.cancelled')
            """,
                (user.id,),
            ).fetchone() == (1,)

    asyncio.run(exercise())


def test_recovery(chat, inspector):
    c, h, path, url, job, user = chat

    async def exercise():
        async with database(
            WorkerSettings(document_storage_root="/tmp/fixture")
        ) as uow:
            worker = KnowledgeWorker(
                uow, Mock(execute=AsyncMock(side_effect=LLMTimeout()))
            )
            claim = await worker.claim(job)
            assert await worker.heartbeat(claim)
            inspector.execute(
                "UPDATE infra.jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
                (job,),
            )
            assert not await worker.heartbeat(claim)
            await worker.recover()
            assert c.get(url).json()["status"] == "QUEUED"
            inspector.execute(
                "UPDATE infra.jobs SET available_at=now() WHERE id=%s", (job,)
            )
            await worker.run(job)
            await worker.finish(claim, None, "STALE")
            assert c.get(url).json()["error_code"] == "LLM_TIMEOUT"
            assert c.get(url + "/events").text.count("event: execution.failed") == 1

    asyncio.run(exercise())


def test_stream_revocation_limits_and_heartbeat(chat, inspector, monkeypatch):
    client, _, _, url, _, user = chat
    monkeypatch.setattr(execution_api, "HEARTBEAT", 0.05)
    monkeypatch.setattr(execution_api, "POLL", 0.02)
    redis = client.app_state["chat_http"].streams
    key = f"contextops:streams:{user.tenant_id}:{user.id}"

    def slots():
        return client.portal.call(redis.zcard, key)

    with ThreadPoolExecutor(3) as pool:
        streams = [pool.submit(client.get, url + "/events") for _ in range(3)]
        try:
            for _ in range(100):
                if slots() == 3:
                    break
                time.sleep(0.02)
            assert slots() == 3
            assert client.get(url + "/events").status_code == 429
            time.sleep(0.2)
        finally:
            inspector.execute(
                "UPDATE identity.sessions SET revoked_at=now() WHERE user_id=%s",
                (user.id,),
            )
        for stream in streams:
            result = stream.result(timeout=4)
            assert ": heartbeat" in result.text and "execution.queued" in result.text
            assert result.headers["cache-control"] == "no-cache, no-transform"
    assert slots() == 0
    assert client.get(url + "/events").status_code == 401


def test_other_owner_cannot_read_cancel_delete_or_stream(chat):
    client, _, path, url, _, _ = chat
    login(client, seed_user().email)
    headers = csrf_headers(client)
    assert client.get(url).status_code == 404
    assert client.get(url + "/events").status_code == 404
    assert client.post(url + "/cancel", headers=headers).status_code == 404
    assert client.delete(path, headers=headers).status_code == 404


@pytest.mark.parametrize("dispatched", [False, True])
def test_delete_action_boundary(chat, inspector, dispatched):
    client, headers, path, url, job, user = chat

    async def seed():
        async with app_database() as uow:
            return await seed_work(uow, AuthorizationContext(user.tenant_id, user.id))

    work = asyncio.run(seed())
    execution = UUID(url.split("/")[-1])
    inspector.execute(
        "UPDATE actions.actions SET execution_id=%s,origin='AGENT',status='EXECUTING' WHERE id=%s",
        (execution, work.action),
    )
    if dispatched:
        inspector.execute(
            "UPDATE actions.action_attempts SET status='DISPATCHING',dispatch_started_at=now() WHERE id=%s",
            (work.attempt,),
        )
    assert client.delete(path, headers=headers).status_code == 204
    assert client.get(url).status_code == 404
    state = inspector.execute(
        """
        SELECT a.status,p.status,e.status FROM actions.actions a JOIN actions.action_attempts p ON p.action_id=a.id
        JOIN agent.executions e ON e.id=a.execution_id WHERE a.id=%s
    """,
        (work.action,),
    ).fetchone()
    assert state == (
        ("EXECUTING", "DISPATCHING", "QUEUED")
        if dispatched
        else ("CANCELLED", "CANCELLED", "CANCELLED")
    )


def test_cursor_scope_gap_and_expiry(chat, inspector):
    client, headers, path, url, job, user = chat
    assert client.post(url + "/cancel", headers=headers).status_code == 202
    frames = client.get(url + "/events").text.strip().split("\n\n")
    token = frames[0].splitlines()[0][4:]
    other = create(client, headers)
    second = client.post(other + "/messages", headers=headers, json=message()).headers[
        "location"
    ]
    assert (
        client.get(second + "/events", headers={"Last-Event-ID": token}).status_code
        == 400
    )
    execution = UUID(url.split("/")[-1])
    inspector.execute(
        "DELETE FROM agent.execution_events WHERE execution_id=%s AND sequence_number=1",
        (execution,),
    )
    assert "stream.resync_required" in client.get(url + "/events").text
    assert (
        "stream.resync_required"
        in client.get(url + "/events", headers={"Last-Event-ID": token}).text
    )
    inspector.execute(
        "UPDATE agent.executions SET completed_at=now()-interval '8 days' WHERE id=%s",
        (execution,),
    )
    assert (
        "stream.resync_required"
        in client.get(
            url + "/events", headers={"Last-Event-ID": frames[-1].splitlines()[0][4:]}
        ).text
    )


@pytest.mark.parametrize("revoke", ["source", "owner", "failure"])
def test_publication_rechecks(corpus, chat, inspector, revoke):
    client, _, path, url, job, user = chat
    document, version, chunk = corpus
    edition = version(document())
    key = chunk(edition)

    async def exercise():
        async with database(
            WorkerSettings(document_storage_root="/tmp/fixture")
        ) as uow:

            async def generate(*args, **kwargs):
                if revoke == "source":
                    inspector.execute(
                        "UPDATE knowledge.documents SET active_version_id=NULL WHERE id=%s",
                        (edition[0],),
                    )
                elif revoke == "owner":
                    inspector.execute(
                        "UPDATE identity.users SET status='INACTIVE' WHERE id=%s",
                        (user.id,),
                    )
                else:
                    raise RuntimeError("sensitive provider failure")
                return Mock(
                    answer="late",
                    answer_status="ANSWERED",
                    citations=(Mock(chunk_id=key, document_version_id=edition[2]),),
                )

            worker = KnowledgeWorker(uow, Mock(execute=generate, cursor_key=b"test"))
            await worker.run(job)

    asyncio.run(exercise())
    assert inspector.execute(
        "SELECT count(*) FROM agent.messages WHERE user_id=%s", (user.id,)
    ).fetchone() == (1,)
    if revoke == "owner":
        assert client.get(url).status_code == 401
    else:
        state = client.get(url).json()
        assert state["status"] == "FAILED"
        assert state["error_code"] == (
            "EVIDENCE_UNAVAILABLE" if revoke == "source" else "EXECUTION_FAILED"
        )
        assert "sensitive" not in client.get(url + "/events").text
        assert len(client.get(path + "/messages").json()["items"]) == 1
