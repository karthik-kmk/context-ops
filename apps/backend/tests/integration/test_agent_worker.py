"""Restricted-role interactive jobs with deterministic inference and mailbox fixtures."""

import asyncio
import json
import os
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid5

import pytest
from psycopg.conninfo import make_conninfo
from test_auth_api import csrf_headers, login, seed_user
from test_chat_api import create, message
from test_database import ADMIN_OTHER_TENANT
from test_document_upload_api import client_for
from test_document_upload_api import inspector as inspector
from test_execution import database
from test_vector_retrieval_pg import corpus as corpus

from contextops.modules.agent.execution import (
    FenceLost,
    InteractiveJob,
    KnowledgeWorker,
)
from contextops.modules.agent.graph import PostgresAgentGraph
from contextops.modules.agent.reads import AgentReads
from contextops.modules.integrations.mail import MailPage, Summary
from contextops.modules.retrieval.domain import RetrievalMode, RetrievalQuery
from contextops.modules.retrieval.evidence import (
    EvidenceItem,
    EvidenceKind,
    EvidenceResult,
)
from contextops.modules.retrieval.postgres import PostgresEvidenceRevalidator
from contextops.shared.config import DispatcherSettings, WorkerSettings
from contextops.shared.database import AuthorizationContext
from contextops.shared.jobs.application import Dispatcher
from contextops.shared.jobs.outbox_postgres import PostgresOutbox
from contextops.shared.llm.schemas import LLMResponse, ToolCall

pytestmark = pytest.mark.skipif(
    os.getenv("CONTEXTOPS_DATABASE_INTEGRATION") != "1"
    or not os.getenv("CONTEXTOPS_CHECKPOINTER_PASSWORD"),
    reason="disposable interactive harness required",
)


@pytest.fixture
def submitted(tmp_path, inspector):
    user = seed_user()
    inspector.execute(
        """INSERT INTO integrations.connections(tenant_id,user_id,provider,provider_account_id,provider_email,status,granted_scopes,connected_at)
        VALUES(%s,%s,'GMAIL',%s,'worker@example.invalid','CONNECTED',ARRAY[]::text[],now())""",
        (user.tenant_id, user.id, str(user.id)),
    )
    with client_for(tmp_path, "198.51.100.219") as c:
        login(c, user.email)
        headers = csrf_headers(c)
        path = create(c, headers, "AGENT")
        body = message()
        response = c.post(path + "/messages", headers=headers, json=body)
        assert response.status_code == 202, response.text
        assert (
            c.post(path + "/messages", headers=headers, json=body).json()
            == response.json()
        )
        execution = UUID(response.json()["execution_id"])
        (job,) = inspector.execute(
            "SELECT id FROM infra.jobs WHERE resource_id=%s AND job_type='AGENT_EXECUTION' AND queue_name='interactive'",
            (execution,),
        ).fetchone()
        yield (
            c,
            headers,
            path,
            response.headers["location"],
            job,
            execution,
            AuthorizationContext(user.tenant_id, user.id),
        )
        inspector.execute(
            "DELETE FROM agent.message_citations WHERE user_id=%s", (user.id,)
        )


def make_worker(uow, model, search, mail):
    dsn = make_conninfo(
        host="postgres",
        dbname="contextops",
        password=os.environ["CONTEXTOPS_CHECKPOINTER_PASSWORD"],
    )
    graph = PostgresAgentGraph(
        uow, model, dsn, AgentReads(search, PostgresEvidenceRevalidator(uow), mail)
    )
    return KnowledgeWorker(uow, Mock(cursor_key=b"fixture"), graph)


def test_agent_delivery(corpus, submitted, inspector):
    c, h, path, url, job, execution, owner = submitted
    doc, version, chunk = corpus
    key = chunk(version(doc()))

    async def exercise():
        async with (
            database(DispatcherSettings.model_validate({})) as outbox,
            database(WorkerSettings(document_storage_root="/tmp/fixture")) as uow,
        ):
            publisher = AsyncMock()
            await Dispatcher(
                PostgresOutbox(outbox, "interactive"), publisher
            ).dispatch_batch(asyncio.Event())
            publisher.publish.assert_any_await(job)
            current = await PostgresEvidenceRevalidator(uow).current(
                RetrievalQuery("fixture"), owner, (key,)
            )
            item = EvidenceItem(current[key], EvidenceKind.ANCHOR, key)
            search = Mock(
                execute=AsyncMock(
                    return_value=EvidenceResult(
                        (item,), "", 0, RetrievalMode.HYBRID, (), False
                    )
                )
            )
            mail = Mock()
            mail.for_execution.return_value.list_messages = AsyncMock(
                return_value=MailPage(
                    (
                        Summary(
                            "mailid",
                            "thread",
                            None,
                            "Private subject",
                            "private snippet",
                            datetime.now(UTC),
                            (),
                            False,
                            False,
                        ),
                    ),
                    None,
                )
            )
            ids = [f"ev-{uuid5(execution, 'mail:mailid')}", item.evidence_id]
            model = Mock(
                generate=AsyncMock(
                    side_effect=[
                        LLMResponse(
                            text="",
                            tool_calls=(
                                ToolCall(
                                    name="search_knowledge",
                                    arguments={"query": "private-query"},
                                    id="secret-id",
                                ),
                                ToolCall(
                                    name="search_emails",
                                    arguments={"query": "private-query"},
                                ),
                            ),
                        ),
                        LLMResponse(
                            text=json.dumps(
                                dict(
                                    answer_status="ANSWERED",
                                    answer=f"[{ids[0]}] [{ids[1]}] Fact",
                                    citations=ids,
                                )
                            )
                        ),
                    ]
                )
            )
            worker = make_worker(uow, model, search, mail)
            with pytest.raises(PermissionError):
                await worker.graph.run(ADMIN_OTHER_TENANT, execution)
            await worker.run(job)
            await worker.run(job)
            assert model.generate.await_count == 2

    asyncio.run(exercise())
    assert c.get(url).json()["status"] == "COMPLETED", c.get(url).text
    messages = c.get(path + "/messages").json()["items"]
    assert len(messages) == 2
    first, second = messages[-1]["citations"]
    assert first["gmail_message_id"] == "mailid" and second["chunk_id"] == str(key)
    assert [first["citation_number"], second["citation_number"]] == [1, 2]
    stream = c.get(url + "/events").text
    assert (
        stream.count("event: tool.started")
        == stream.count("event: tool.completed")
        == 2
    )
    assert "search_knowledge" in stream and "search_emails" in stream
    assert all(
        x not in stream
        for x in (
            "private-query",
            "secret-id",
            "Private subject",
            "Fact",
            "private snippet",
        )
    )
    cursor = stream.split("\n\n")[2].splitlines()[0][4:]
    assert (
        c.get(url + "/events", headers={"Last-Event-ID": cursor}).text
        == stream.split("\n\n", 3)[3]
    )


@pytest.mark.parametrize("cancel", [True, False])
def test_agent_recovery(submitted, inspector, cancel):
    c, h, path, url, job, execution, owner = submitted

    async def exercise():
        async with database(
            WorkerSettings(document_storage_root="/tmp/fixture")
        ) as uow:
            model = Mock(
                generate=AsyncMock(
                    return_value=LLMResponse(
                        text="",
                        tool_calls=(
                            ToolCall(
                                name="propose_email_draft",
                                arguments={"body": "confidential draft"},
                            ),
                        ),
                    )
                )
            )
            mail = Mock()
            worker = make_worker(uow, model, Mock(), mail)
            claim = await worker.claim(job)
            assert claim and claim.agent and await worker.heartbeat(claim)
            if cancel:
                assert c.post(url + "/cancel", headers=h).status_code == 202
            else:
                inspector.execute(
                    "UPDATE infra.jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
                    (job,),
                )
                await worker.recover()
                inspector.execute(
                    "UPDATE infra.jobs SET available_at=now() WHERE id=%s", (job,)
                )
            with pytest.raises(FenceLost):
                await InteractiveJob(uow, claim).check()
            await worker.finish(claim, None, "STALE")
            await worker.run(job)
            await worker.run(job)
            if cancel:
                assert c.get(url).json()["status"] == "CANCELLED"
                model.generate.assert_not_awaited()
                assert inspector.execute(
                    "SELECT status FROM infra.jobs WHERE id=%s", (job,)
                ).fetchone() == ("CANCELLED",)
            else:
                model.generate.assert_awaited_once()
                state = c.get(url).json()
                assert (
                    state["status"] == "AWAITING_APPROVAL"
                    and state["pending_action_id"]
                ), state
                assert inspector.execute(
                    "SELECT status,claim_token FROM infra.jobs WHERE id=%s", (job,)
                ).fetchone() == ("SUCCEEDED", None)
                assert inspector.execute(
                    "SELECT count(*) FROM actions.actions WHERE execution_id=%s",
                    (execution,),
                ).fetchone() == (1,)
                assert inspector.execute(
                    "SELECT count(*) FROM infra.jobs WHERE resource_id=%s",
                    (state["pending_action_id"],),
                ).fetchone() == (0,)
                stream = c.get(url + "/events").text
                assert (
                    "execution.resumed" in stream
                    and "action.proposed" in stream
                    and "execution.awaiting_approval" in stream
                )
                assert (
                    "confidential" not in stream and "execution.completed" not in stream
                )
                assert c.post(url + "/cancel", headers=h).status_code == 202
                assert inspector.execute(
                    "SELECT status FROM actions.actions WHERE execution_id=%s",
                    (execution,),
                ).fetchone() == ("CANCELLED",)
            assert not mail.mock_calls

    asyncio.run(exercise())
