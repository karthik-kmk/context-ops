import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import psycopg
import pytest
from test_auth_api import csrf_headers, login, seed_user
from test_chat_api import create, message
from test_database import pytestmark as database_mark
from test_document_upload_api import inspector as inspector
from test_execution import database
from test_mail_api import MailProvider, browser, connect
from test_mail_api import settings as settings

from contextops.modules.actions.management import Actions
from contextops.modules.actions.postgres import PostgresProposals
from contextops.modules.actions.proposals import Binding
from contextops.modules.identity.domain import Role
from contextops.modules.integrations.mail import ConnectionRef
from contextops.shared.config import WorkerSettings
from contextops.shared.database import AuthorizationContext

pytestmark = database_mark
BASE = "/api/v1/actions"
EMAIL = dict(to=["a@EXAMPLE.invalid"], subject="Hello", body="private")
SEND = dict(action_type="SEND_EMAIL", payload=EMAIL)


@pytest.fixture
def owner(settings):
    fake = MailProvider()
    with browser(fake, settings) as client:
        login(client, seed_user().email)
        connect(client)
        yield client, csrf_headers(client), fake


def propose(client, h, body=SEND):
    response = client.post(
        BASE, headers={**h, "Idempotency-Key": str(uuid4())}, json=body
    )
    assert response.status_code == 201, response.text
    return response.headers["location"], response.json()


def exact(action):
    v = action["current_version"]
    return dict(version_id=v["id"], payload_hash=v["payload_hash"])


def test_review(owner, settings, inspector):
    c, h, fake = owner
    key = {**h, "Idempotency-Key": "compose-1"}
    assert c.post(BASE, json=SEND).status_code == 403
    r = c.post(BASE, headers=key, json=SEND)
    assert r.status_code == 201, r.text
    path = r.headers["location"]
    original = r.json()
    assert original["current_version"]["payload"]["to"] == ["a@example.invalid"]
    with browser(fake, settings) as admin:
        login(admin, seed_user(role=Role.ADMIN).email)
        assert admin.get(path).status_code == 404
        assert admin.get(BASE).json()["items"] == []
        assert (
            admin.post(
                path + "/approve", headers=csrf_headers(admin), json=exact(original)
            ).status_code
            == 404
        )
    patch = dict(
        expected_version_id=exact(original)["version_id"],
        payload={**EMAIL, "body": "edited"},
    )
    edited = c.patch(path, headers=h, json=patch)
    assert edited.status_code == 200, edited.text
    current = edited.json()
    assert current["expires_at"] == original["expires_at"]
    assert c.patch(path, headers=h, json=patch).status_code == 409
    assert c.post(BASE, headers=key, json=SEND).json() == current
    assert (
        c.post(
            BASE, headers=key, json={**SEND, "payload": patch["payload"]}
        ).status_code
        == 409
    )
    assert (
        c.post(path + "/approve", headers=h, json=exact(original)).json()["code"]
        == "ACTION_VERSION_CONFLICT"
    )
    assert (
        c.post(
            path + "/approve",
            headers=h,
            json={**exact(current), "payload_hash": "0" * 64},
        ).json()["code"]
        == "ACTION_PAYLOAD_HASH_MISMATCH"
    )

    def approve(_):
        return c.post(path + "/approve", headers=h, json=exact(current))

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(approve, range(2))
    assert a.status_code == b.status_code == 202 and a.json() == b.json()
    assert c.post(path + "/reject", headers=h, json=exact(current)).status_code == 409
    assert c.patch(path, headers=h, json=patch).status_code == 409
    id = original["id"]
    assert inspector.execute(
        "SELECT payload->>'body' FROM actions.action_versions WHERE action_id=%s ORDER BY version_number",
        (id,),
    ).fetchall() == [("private",), ("edited",)]
    assert inspector.execute(
        """SELECT j.status FROM infra.jobs j JOIN infra.outbox_events o ON o.job_id=j.id
     JOIN actions.action_approvals p ON p.action_id=j.resource_id JOIN audit.events e ON e.resource_id=p.action_id
     WHERE j.resource_id=%s AND e.event_type='action.approved' AND o.status='PENDING'""",
        (id,),
    ).fetchall() == [("PENDING",)]
    with psycopg.connect(
        host=settings.postgres_host,
        dbname=settings.postgres_db,
        user="contextops_dispatcher",
        password=os.environ["CONTEXTOPS_DISPATCHER_PASSWORD"],
    ) as dispatcher:
        assert (
            dispatcher.execute(
                "SELECT id FROM infra.jobs WHERE queue_name='actions'"
            ).fetchall()
            == []
        )
    assert fake.requests == 0
    assert c.post(path + "/cancel", headers=h).json()["status"] == "CANCELLED"


def test_validation_and_expiry(owner, inspector):
    c, h, fake = owner
    for payload in (
        {**EMAIL, "subject": "a\r\nBcc:b"},
        {**EMAIL, "body": "x" * 32001},
        {**EMAIL, "to": ["a@example.invalid"] * 21},
    ):
        assert (
            c.post(
                BASE,
                headers={**h, "Idempotency-Key": "invalid"},
                json={**SEND, "payload": payload},
            ).json()["code"]
            == "INVALID_ACTION_PAYLOAD"
        )
    reply = dict(
        action_type="REPLY_TO_THREAD",
        payload=dict(
            to=["test@example.invalid"],
            thread_id="t1",
            reply_to_message_id="m1",
            subject="Hello",
            body="ok",
        ),
    )
    path, r = propose(c, h, reply)
    reply["payload"]["thread_id"] = "t2"
    assert (
        c.post(BASE, headers={**h, "Idempotency-Key": "wrong"}, json=reply).json()[
            "code"
        ]
        == "INVALID_REPLY_REFERENCE"
    )
    inspector.execute(
        "UPDATE actions.actions SET created_at=now()-interval '25 hours',expires_at=now()-interval '1 hour' WHERE id=%s",
        (r["id"],),
    )
    assert (
        c.post(path + "/approve", headers=h, json=exact(r)).json()["code"]
        == "ACTION_EXPIRED"
    )
    path, d = propose(c, h, dict(action_type="CREATE_EMAIL_DRAFT", payload={}))
    page = c.get(BASE + "?limit=1").json()
    assert "body" not in page["items"][0]["current_version"]["payload"]
    params = dict(limit=1, cursor=page["next_cursor"])
    assert c.get(BASE, params=params).json()["items"][0]["id"] == r["id"]
    assert c.get(BASE, params={**params, "origin": "AGENT"}).status_code == 400
    inspector.execute(
        "UPDATE integrations.connections SET status='REAUTH_REQUIRED' WHERE id=(SELECT connection_id FROM actions.actions WHERE id=%s)",
        (d["id"],),
    )
    assert (
        c.post(path + "/approve", headers=h, json=exact(d)).json()["code"]
        == "GMAIL_REAUTH_REQUIRED"
    )
    inspector.execute(
        "UPDATE integrations.connections SET status='DISCONNECTED',disconnected_at=now(),connection_version=connection_version+1 WHERE id=(SELECT connection_id FROM actions.actions WHERE id=%s)",
        (d["id"],),
    )
    assert (
        c.post(path + "/approve", headers=h, json=exact(d)).json()["code"]
        == "GMAIL_CONNECTION_CHANGED"
    )
    assert c.get(path).json()["sender_email"] is None


@pytest.mark.parametrize("verb", ["reject", "cancel", "approve"])
def test_linked(owner, inspector, verb):
    c, h, _ = owner
    path, r = propose(c, h)
    chat = create(c, h, "AGENT")
    execution = c.post(chat + "/messages", headers=h, json=message()).json()[
        "execution_id"
    ]
    inspector.execute(
        "UPDATE actions.actions SET execution_id=%s, origin='AGENT' WHERE id=%s",
        (execution, r["id"]),
    )
    seq = inspector.execute(
        "UPDATE agent.executions SET status='AWAITING_APPROVAL' WHERE id=%s RETURNING next_event_sequence",
        (execution,),
    ).fetchone()[0]
    original = Binding(action_id=r["id"], **exact(r))
    if verb == "approve":
        r = c.patch(
            path,
            headers=h,
            json=dict(
                expected_version_id=str(original.version_id),
                payload={**EMAIL, "subject": "edited"},
            ),
        ).json()
    for _ in range(2):
        result = c.post(
            path + "/" + verb, headers=h, json=exact(r) if verb != "cancel" else None
        )
        assert result.status_code == (202 if verb == "approve" else 200), result.text
    expected = {
        "approve": ("AWAITING_APPROVAL", []),
        "reject": ("COMPLETED", ["action.completed", "execution.completed"]),
        "cancel": ("CANCELLED", ["execution.cancelled"]),
    }
    status, events = expected[verb]
    assert inspector.execute(
        "SELECT status,next_event_sequence FROM agent.executions WHERE id=%s",
        (execution,),
    ).fetchone() == (status, seq + len(events))
    assert inspector.execute(
        "SELECT event_type FROM agent.execution_events WHERE execution_id=%s AND sequence_number>=%s ORDER BY sequence_number",
        (execution, seq),
    ).fetchall() == [(e,) for e in events]
    if verb == "approve":
        assert inspector.execute(
            "SELECT status FROM infra.jobs WHERE resource_id=%s AND job_type='AGENT_RESUME'",
            (execution,),
        ).fetchall() == [("PENDING",)]

        tenant, user, conn, version = inspector.execute(
            "SELECT tenant_id,user_id,connection_id,connection_version FROM actions.actions WHERE id=%s",
            (r["id"],),
        ).fetchone()

        async def resume():
            async with database(
                WorkerSettings(document_storage_root="/tmp/fixture")
            ) as uow:
                return await PostgresProposals(uow).decision(
                    AuthorizationContext(tenant, user),
                    UUID(execution),
                    ConnectionRef(conn, version),
                    original,
                )

        dispatch = asyncio.run(resume())
        assert (
            str(dispatch.version_id) == exact(r)["version_id"]
            and dispatch.payload_hash == exact(r)["payload_hash"]
        )


def test_rollback_and_dispatch_boundary(owner, inspector, monkeypatch):
    c, h, _ = owner
    path, r = propose(c, h)

    async def fail(*args):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as scope:
        scope.setattr(Actions, "audit", fail)
        assert c.post(path + "/approve", headers=h, json=exact(r)).status_code == 500
    assert c.get(path).json() == r
    assert (
        inspector.execute(
            "SELECT id FROM infra.jobs WHERE resource_id=%s", (r["id"],)
        ).fetchall()
        == []
    )
    assert c.post(path + "/approve", headers=h, json=exact(r)).status_code == 202
    inspector.execute(
        """INSERT INTO actions.action_attempts
        (tenant_id,user_id,action_id,action_version_id,approval_id,attempt_number,status,operation_key,rfc_message_id,started_at,dispatch_started_at)
        SELECT tenant_id,user_id,action_id,action_version_id,id,1,'DISPATCHING',gen_random_uuid(),'fixture',now(),now()
        FROM actions.action_approvals WHERE action_id=%s""",
        (r["id"],),
    )
    assert c.post(path + "/cancel", headers=h).json()["code"] == "ACTION_CANNOT_CANCEL"
    assert inspector.execute(
        "SELECT status FROM actions.action_attempts WHERE action_id=%s", (r["id"],)
    ).fetchone() == ("DISPATCHING",)
