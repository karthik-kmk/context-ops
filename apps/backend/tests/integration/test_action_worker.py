"""Exercise actual approval, dispatcher, worker, checkpoint and private SDK boundaries."""

import asyncio
import base64
import json
import os
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import SecretStr
from test_action_api import exact, propose
from test_action_api import owner as owner
from test_agent_worker import make_worker
from test_chat_api import create, message
from test_document_upload_api import inspector as inspector
from test_execution import database
from test_mail_api import settings as settings

from contextops.modules.actions.gmail_write import GmailWriter, Outcome
from contextops.modules.actions.worker import ActionWorker, Lost
from contextops.modules.integrations.grants import GrantIssuer
from contextops.modules.integrations.tokens import Access
from contextops.shared.config import DispatcherSettings, WorkerSettings
from contextops.shared.jobs.outbox_postgres import PostgresOutbox
from contextops.shared.llm.schemas import LLMResponse, ToolCall
from gmail_read.writes import Sent

pytestmark = pytest.mark.skipif(
    os.getenv("CONTEXTOPS_DATABASE_INTEGRATION") != "1"
    or not os.getenv("CONTEXTOPS_MCP_PASSWORD")
    or not os.getenv("CONTEXTOPS_CHECKPOINTER_PASSWORD"),
    reason="requires -ActionWorkerVerification",
)


@pytest.mark.parametrize(
    "mode",
    [
        "manual",
        "agent",
        "resume_exhausted",
        "lost",
        "crash",
        "inactive",
        "wrong_owner",
        "disconnect",
        "expired",
        "stale",
    ],
)
def test_worker(owner, inspector, monkeypatch, mode):
    from grants import PostgresLedger, Verifier
    from server import Discovery

    c, h, _ = owner
    monkeypatch.setenv("PGPASSWORD", os.environ["CONTEXTOPS_MCP_PASSWORD"])
    key = generate_private_key(65537, 2048)
    verifier = Verifier(
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
        PostgresLedger(),
    )
    posts = []
    reads = []
    evidence = "missing"

    def provider(req):
        if req.method == "POST":
            assert req.url.path.endswith("/messages/send")
            posts.append(json.loads(req.content)["raw"])
            if mode == "lost":
                raise httpx.ReadTimeout("lost")
            return httpx.Response(200, json=dict(id="m1", threadId="t1"))
        reads.append(req.url.path)
        assert req.method == "GET"
        if req.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "owner@example.invalid"})
        ref = dict(id="m1", threadId="t1")
        if req.url.path.endswith("/messages"):
            assert req.url.params["q"].startswith("rfc822msgid:")
            return httpx.Response(
                200,
                json={
                    "messages": [ref]
                    * {"missing": 0, "ambiguous": 2, "unique": 1}[evidence]
                },
            )
        assert req.url.path.endswith("/messages/m1")
        raw = b"From: owner@example.invalid\r\n" + base64.urlsafe_b64decode(posts[0])
        return httpx.Response(
            200,
            json=dict(
                **ref, labelIds=["SENT"], raw=base64.urlsafe_b64encode(raw).decode()
            ),
        )

    app = Discovery("d" * 40, verifier, httpx.MockTransport(provider))

    def one(sql, *params):
        return inspector.execute(sql, params).fetchone()[0]

    def job(resource, kind):
        return one(
            "SELECT id FROM infra.jobs WHERE resource_id=%s AND job_type=%s ORDER BY created_at DESC LIMIT 1",
            resource,
            kind,
        )

    async def exercise():
        nonlocal evidence
        async with (
            database(WorkerSettings(document_storage_root="/tmp/fixture")) as uow,
            database(DispatcherSettings.model_validate({})) as dispatcher,
            app.app.router.lifespan_context(app.app),
        ):

            async def publish(queue, id):
                box = PostgresOutbox(dispatcher, queue)
                deliveries = await box.claim()
                assert id in [d.job_id for d in deliveries]
                for d in deliveries:
                    assert await box.acknowledge(d)

            if mode in ("agent", "resume_exhausted"):
                path = create(c, h, "AGENT")
                execution = UUID(
                    c.post(path + "/messages", headers=h, json=message()).json()[
                        "execution_id"
                    ]
                )
                model = Mock(
                    generate=AsyncMock(
                        side_effect=[
                            LLMResponse(
                                text="",
                                tool_calls=(
                                    ToolCall(
                                        name="propose_send_email",
                                        arguments=dict(
                                            to=["test@example.invalid"],
                                            subject="Review",
                                            body="fixture",
                                        ),
                                    ),
                                ),
                            )
                        ]
                    )
                )
                interactive = make_worker(uow, model, Mock(), Mock())
                await interactive.run(job(execution, "AGENT_EXECUTION"))
                action = one(
                    "SELECT id FROM actions.actions WHERE execution_id=%s", execution
                )
                path = f"/api/v1/actions/{action}"
                original = c.get(path).json()
                proposal = c.patch(
                    path,
                    headers=h,
                    json=dict(
                        expected_version_id=original["current_version"]["id"],
                        payload=dict(
                            to=["test@example.invalid"],
                            subject="Edited",
                            body="approved edit",
                        ),
                    ),
                ).json()
            else:
                path, proposal = propose(c, h)
                action = UUID(proposal["id"])
            assert (
                c.post(path + "/approve", headers=h, json=exact(proposal)).status_code
                == 202
            )
            if mode in ("agent", "resume_exhausted"):
                resume = ActionWorker(uow, graph=interactive.graph)
                rid = job(execution, "AGENT_RESUME")
                await publish("resume", rid)
                # Crash after checkpoint completion but before scheduling the action.
                interrupted = await resume.claim(rid)
                assert interrupted and await resume.execute(interrupted)
                inspector.execute(
                    "UPDATE infra.jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
                    (rid,),
                )
                if mode == "resume_exhausted":
                    assert await resume.claim(rid, recover=True)
                    inspector.execute(
                        "UPDATE infra.jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
                        (rid,),
                    )
                    await resume.recover()
                    await resume.recover()
                    assert (
                        one("SELECT status FROM infra.jobs WHERE id=%s", rid)
                        == "FAILED"
                    )
                    assert (
                        one("SELECT status FROM actions.actions WHERE id=%s", action)
                        == "FAILED"
                    )
                    assert not posts
                    return
                await resume.recover()
                await resume.run(rid)
                assert (
                    one("SELECT status FROM agent.executions WHERE id=%s", execution)
                    == "AWAITING_ACTION"
                )
                assert model.generate.await_count == 1
            jid = job(action, "ACTION_EXECUTION")
            await publish("actions", jid)
            conn, version = inspector.execute(
                "SELECT connection_id,connection_version FROM actions.actions WHERE id=%s",
                (action,),
            ).fetchone()
            tokens = AsyncMock()
            tokens.access.return_value = Access(
                conn, version, SecretStr("fake-access"), 1
            )
            writer = GmailWriter(
                GrantIssuer(uow, key),
                tokens,
                httpx.ASGITransport(app=app),
                SecretStr("d" * 40),
            )
            worker = ActionWorker(uow, writer=writer)
            if mode == "disconnect":
                inspector.execute(
                    "UPDATE integrations.connections SET connection_version=connection_version+1 WHERE id=%s",
                    (conn,),
                )
            if mode == "expired":
                inspector.execute(
                    "UPDATE actions.actions SET expires_at=now()-interval '1 minute',created_at=now()-interval '1 day' WHERE id=%s",
                    (action,),
                )
            if mode == "stale":
                inspector.execute(
                    "UPDATE actions.action_versions SET payload=jsonb_set(payload,'{body}',to_jsonb('tampered'::text)) WHERE action_id=%s",
                    (action,),
                )
            if mode == "wrong_owner":
                inspector.execute(
                    """UPDATE infra.jobs j SET owner_user_id=(SELECT id FROM identity.users u WHERE u.tenant_id=j.tenant_id AND u.id<>j.owner_user_id AND status='ACTIVE' LIMIT 1) WHERE j.id=%s""",
                    (jid,),
                )
                await worker.run(jid)
                assert not posts and not tokens.access.called
                return
            if mode in ("crash", "inactive"):
                claim = await worker.claim(jid)
                assert claim and await worker.heartbeat(claim)
                inspector.execute(
                    "UPDATE infra.jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
                    (jid,),
                )
                if mode == "inactive":
                    inspector.execute(
                        "UPDATE identity.users SET status='INACTIVE',deactivated_at=now() WHERE id=%s",
                        (claim.owner.user_id,),
                    )
                    await worker.recover()
                    assert (
                        one("SELECT status FROM actions.actions WHERE id=%s", action)
                        == "UNCERTAIN"
                    )
                    assert (
                        one(
                            "SELECT status FROM actions.action_attempts WHERE action_id=%s",
                            action,
                        )
                        == "UNCERTAIN"
                    )
                    assert not posts
                    return
                await worker.recover()
                assert not await worker.heartbeat(claim)
                with pytest.raises(Lost):
                    await worker.finish(
                        claim,
                        Outcome(
                            "CONFIRMED",
                            provider=Sent(message_id="late", thread_id="t1"),
                        ),
                    )
            else:
                await asyncio.gather(worker.run(jid), worker.run(jid))
            await worker.run(jid)
            status = c.get(path).json()["status"]
            assert len(posts) == int(mode in ("manual", "agent", "lost"))
            assert status == {
                "lost": "UNCERTAIN",
                "crash": "UNCERTAIN",
                "expired": "EXPIRED",
                "disconnect": "FAILED",
                "stale": "FAILED",
            }.get(mode, "SUCCEEDED")
            if mode == "agent":
                assert (
                    one(
                        "SELECT count(*) FROM agent.messages WHERE execution_id=%s AND role='ASSISTANT'",
                        execution,
                    )
                    == 1
                )
                assert (
                    one("SELECT status FROM agent.executions WHERE id=%s", execution)
                    == "COMPLETED"
                )
                assert (
                    one(
                        "SELECT count(*) FROM agent.execution_events WHERE execution_id=%s AND event_type='execution.completed'",
                        execution,
                    )
                    == 1
                )
                assert model.generate.await_count == 1
            if mode == "crash":
                inspector.execute(
                    "UPDATE actions.action_attempts SET provider_thread_id='evidence' WHERE action_id=%s",
                    (action,),
                )
                for count in range(1, 6):
                    check = job(action, "ACTION_RECONCILIATION")
                    inspector.execute(
                        "UPDATE infra.jobs SET available_at=now() WHERE id=%s", (check,)
                    )
                    assert await worker.claim(check)
                    await worker.run(check, recover=True)
                    assert (
                        one("SELECT status FROM infra.jobs WHERE id=%s", check)
                        == "RUNNING"
                    )
                    inspector.execute(
                        "UPDATE infra.jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
                        (check,),
                    )
                    await worker.recover()
                    await worker.run(check, recover=True)
                    assert (
                        one(
                            """SELECT reconciliation_count FROM actions.action_attempts
                        WHERE action_id=%s AND status='UNCERTAIN' AND provider_thread_id='evidence'""",
                            action,
                        )
                        == count
                    )
                assert job(action, "ACTION_RECONCILIATION") == check
                assert not posts and not reads
            if mode == "lost":
                for evidence in ("missing", "ambiguous", "unique"):
                    check = job(action, "ACTION_RECONCILIATION")
                    assert c.post(path + "/reconcile", headers=h).status_code == 202
                    assert job(action, "ACTION_RECONCILIATION") == check
                    inspector.execute(
                        "UPDATE infra.jobs SET available_at=now() WHERE id=%s", (check,)
                    )
                    inspector.execute(
                        "UPDATE infra.outbox_events SET available_at=now() WHERE job_id=%s",
                        (check,),
                    )
                    await publish("actions", check)
                    await worker.run(check)
                    await worker.run(check)
                    assert len(posts) == 1
                    assert c.get(path).json()["status"] == (
                        "SUCCEEDED" if evidence == "unique" else "UNCERTAIN"
                    )
                assert (
                    len(reads) == 7
                    and c.post(path + "/reconcile", headers=h).status_code == 409
                )
            if mode in ("manual", "agent", "lost"):
                assert c.get(path).json()["outcome"]["provider_message_id"] == "m1"
                assert (
                    one(
                        "SELECT count(*) FROM audit.events WHERE resource_id=%s AND event_type='action.dispatching'",
                        action,
                    )
                    == 1
                )

    asyncio.run(exercise())
