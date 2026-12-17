from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from test_auth_api import csrf_headers, login, seed_user
from test_database import pytestmark as database_mark
from test_document_upload_api import client_for
from test_document_upload_api import inspector as inspector

from contextops.bootstrap.dispatcher import CeleryPublisher
from contextops.bootstrap.llm import LazyLLM
from contextops.modules.agent import submission
from contextops.modules.identity.domain import Role

pytestmark = database_mark
BASE = "/api/v1/conversations"


@pytest.fixture(autouse=True)
def forbid_delivery_and_inference(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Submission must not invoke inference or publish to Celery")

    monkeypatch.setattr(CeleryPublisher, "publish", unexpected)
    monkeypatch.setattr(LazyLLM, "generate", unexpected)
    monkeypatch.setattr(LazyLLM, "stream", unexpected)


def create(c, h, mode="KNOWLEDGE"):
    r = c.post(BASE, headers=h, json={"mode": mode})
    assert r.status_code == 201, r.text
    assert r.headers["location"] == BASE + "/" + r.json()["id"]
    return r.headers["location"]


def message():
    return {"client_message_id": str(uuid4()), "content": "Synthetic question"}


def test_routes(tmp_path, inspector):
    owner, admin, mandatory = (
        seed_user(),
        seed_user(role=Role.ADMIN),
        seed_user(mandatory=True),
    )
    with client_for(tmp_path, "198.51.100.211") as c:
        paths = c.get("/openapi.json").json()["paths"]
        for suffix, methods in [
            ("", ("get", "post")),
            ("/{id}", ("get", "patch")),
            ("/{id}/messages", ("get", "post")),
        ]:
            for method in methods:
                responses = paths[BASE + suffix][method]["responses"]
                success = next(v for k, v in responses.items() if k.startswith("2"))
                assert success["content"]["application/json"]["schema"]
        assert c.get(BASE).status_code == 401
        login(c, mandatory.email)
        assert c.get(BASE).status_code == 403
        login(c, owner.email)
        h = csrf_headers(c)
        assert c.post(BASE, json={"mode": "AGENT"}).status_code == 403
        chat = create(c, h)
        other = create(c, h, "AGENT")
        agent_message = message()
        receipt = c.post(other + "/messages", headers=h, json=agent_message)
        assert receipt.status_code == 202
        assert (
            c.post(other + "/messages", headers=h, json=agent_message).json()
            == receipt.json()
        )
        assert c.post(other + "/messages", headers=h, json=message()).status_code == 409
        assert (
            c.post(receipt.headers["location"] + "/cancel", headers=h).status_code
            == 202
        )
        assert c.patch(chat, headers=h, json={"mode": "AGENT"}).status_code == 409
        assert c.patch(chat, headers=h, json={"title": "x" * 201}).status_code == 422
        assert c.patch(chat, headers=h, json={"title": "New title"}).status_code == 200
        assert c.get(chat).json()["title"] == "New title"
        assert c.get(BASE, params={"q": "title", "mode": "KNOWLEDGE"}).json()[
            "items"
        ] == [c.get(chat).json()]
        cursor = c.get(BASE, params={"limit": 1}).json()["next_cursor"]
        assert c.get(BASE, params={"cursor": cursor}).json()["items"] == [
            c.get(chat).json()
        ]
        assert c.get(BASE, params={"cursor": cursor, "q": "x"}).status_code == 400
        url = chat + "/messages"
        assert c.post(url, json=message()).status_code == 403
        assert (
            c.post(
                url, json=message(), headers={**h, "Origin": "https://invalid.example"}
            ).status_code
            == 403
        )
        for bad in (" ", "x" * 8001, "a\x00b"):
            assert (
                c.post(url, json={**message(), "content": bad}, headers=h).status_code
                == 422
            )
        assert c.get(url, params={"cursor": cursor}).status_code == 400
        inspector.execute(
            "UPDATE agent.conversations SET deleted_at=now() WHERE id=%s",
            (other.split("/")[-1],),
        )
        assert c.get(other).status_code == 404
        assert c.post(other + "/messages", headers=h, json=message()).status_code == 404
        login(c, admin.email)
        assert c.get(chat).status_code == 404
        assert c.get(url).status_code == 404
        assert c.post(url, json=message(), headers=csrf_headers(c)).status_code == 404
        assert c.get(BASE, params={"cursor": cursor}).status_code == 400
        inspector.execute(
            "UPDATE identity.users SET status='INACTIVE' WHERE id=%s", (admin.id,)
        )
        assert c.get(BASE).status_code == 401


def counts(inspector, owner):
    return inspector.execute(
        """
        SELECT (SELECT count(*) FROM agent.messages WHERE user_id=%(id)s),
               (SELECT count(*) FROM agent.executions WHERE user_id=%(id)s),
               (SELECT count(*) FROM infra.jobs WHERE owner_user_id=%(id)s),
               (SELECT count(*) FROM infra.outbox_events e JOIN infra.jobs j ON j.id=e.job_id
                WHERE j.owner_user_id=%(id)s)
    """,
        {"id": owner.id},
    ).fetchone()


@pytest.mark.parametrize("identical", [True, False])
def test_racing_submissions(tmp_path, inspector, identical):
    owner = seed_user()
    with client_for(tmp_path, "198.51.100.212" if identical else "198.51.100.213") as c:
        login(c, owner.email)
        h = csrf_headers(c)
        chat = create(c, h)
        url = chat + "/messages"
        payload = message()
        gate = Barrier(2)

        def send(body):
            gate.wait(timeout=10)
            return c.post(url, json=body, headers=h)

        bodies = [payload, payload if identical else message()]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(send, bodies))
        assert sorted(r.status_code for r in results) == [
            202,
            202 if identical else 409,
        ], [r.text for r in results]
        winner = next(i for i, r in enumerate(results) if r.status_code == 202)
        receipt = results[winner].json()
        execution = receipt["execution_id"]
        assert results[winner].headers["Location"] == "/api/v1/executions/" + execution
        if identical:
            assert results[1].json() == receipt
        else:
            assert results[1 - winner].json()["code"] == "EXECUTION_ALREADY_ACTIVE"
        assert receipt["status"] == "QUEUED"
        assert c.get(chat).json()["active_execution_id"] == execution
        history = c.get(url).json()["items"]
        assert len(history) == 1 and history[0]["execution_id"] == execution
        assert history[0]["id"] == receipt["message_id"]
        conflict = c.post(
            url, json={**bodies[winner], "content": "different"}, headers=h
        )
        assert (
            conflict.status_code == 409
            and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        )
        for _ in range(7):
            assert c.post(url, json=bodies[winner], headers=h).json() == receipt
        assert c.post(url, json=bodies[winner], headers=h).status_code == 429
        assert counts(inspector, owner) == (1, 1, 1, 1)
        assert inspector.execute(
            """
            SELECT j.status,e.status,j.job_type,j.queue_name,j.max_attempts
            FROM infra.jobs j JOIN infra.outbox_events e ON j.id=e.job_id
            WHERE j.resource_id=%s AND e.aggregate_id=j.resource_id
        """,
            (execution,),
        ).fetchone() == ("PENDING", "PENDING", "KNOWLEDGE_EXECUTION", "interactive", 2)
        # A later dispatcher test consumes all eligible jobs in this database.
        assert (
            c.post(
                results[winner].headers["Location"] + "/cancel", headers=h
            ).status_code
            == 202
        )


def test_rollback(tmp_path, inspector, monkeypatch):
    owner = seed_user()
    original = submission._enqueue
    reached = []

    async def fail(*args):
        await original(*args)
        reached.append(True)
        raise RuntimeError("sensitive fixture")

    with client_for(tmp_path, "198.51.100.214") as c:
        login(c, owner.email)
        h = csrf_headers(c)
        url = create(c, h) + "/messages"
        payload = message()
        with monkeypatch.context() as patch:
            patch.setattr(submission, "_enqueue", fail)
            response = c.post(url, json=payload, headers=h)
        assert (
            reached and response.status_code == 500 and "sensitive" not in response.text
        )
        assert counts(inspector, owner) == (0, 0, 0, 0)
        accepted = c.post(url, json=payload, headers=h)
        assert accepted.status_code == 202
        assert c.get(url).json()["items"][0]["sequence_number"] == 1
        assert (
            c.post(accepted.headers["Location"] + "/cancel", headers=h).status_code
            == 202
        )
