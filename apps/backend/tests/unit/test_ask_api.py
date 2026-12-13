import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_prompt import item, result

from contextops.bootstrap import llm
from contextops.bootstrap.api import create_app
from contextops.modules.identity.auth import AuthContext, AuthError
from contextops.modules.identity.auth_api import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    AuthHttp,
    auth_http,
)
from contextops.modules.identity.auth_security import CsrfTokens
from contextops.modules.identity.domain import Role
from contextops.modules.retrieval import search_api
from contextops.modules.retrieval.answer import AnswerQuestion
from contextops.modules.retrieval.ask_api import AskHttp, ask_http
from contextops.modules.retrieval.prompt import PromptBuilder
from contextops.shared.llm.exceptions import LLMError, LLMTimeout
from contextops.shared.llm.schemas import LLMResponse

ASK = "/api/v1/knowledge/ask"
ORIGIN = "https://testserver"
BODY = {"question": "fixture"}
SOURCE = item()
KEY = SOURCE.evidence_id


def draft(status="ANSWERED"):
    suffix = " Missing: dates" if status == "PARTIAL" else ""
    return LLMResponse(
        text=json.dumps(
            {
                "answer_status": status,
                "answer": f"Allowed [{KEY}]" + suffix,
                "citations": [KEY],
            }
        )
    )


@pytest.fixture
def runtime():
    app = create_app()
    actor = AuthContext(uuid4(), uuid4(), Role.EMPLOYEE, uuid4(), False)
    profile = AsyncMock(return_value=Mock(context=actor))
    csrf = CsrfTokens(b"x" * 32)
    auth = AuthHttp(Mock(profile=profile), csrf, frozenset({ORIGIN}), True)
    search = Mock(execute=AsyncMock(return_value=result(SOURCE)))
    current = Mock(
        current=AsyncMock(return_value={SOURCE.chunk.chunk_id: SOURCE.chunk})
    )
    provider = Mock(generate=AsyncMock(return_value=draft()))
    general = Mock(check=AsyncMock())
    limiter = Mock(check=AsyncMock())
    ask = AskHttp(
        AnswerQuestion(search, PromptBuilder(), provider, current), general, limiter
    )
    app.dependency_overrides[auth_http] = lambda: auth
    app.dependency_overrides[ask_http] = lambda: ask
    app.dependency_overrides[search_api.search_http] = lambda: search_api.SearchHttp(
        search, Mock(check=AsyncMock())
    )
    token = csrf.issue("session")
    with TestClient(app, base_url=ORIGIN) as client:
        client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": token})
        client.cookies.update({SESSION_COOKIE: "session", CSRF_COOKIE: token})
        yield SimpleNamespace(
            client=client,
            profile=profile,
            actor=actor,
            provider=provider,
            search=search,
            current=current,
            limiter=limiter,
            general=general,
        )


@pytest.mark.parametrize("status", ["ANSWERED", "PARTIAL"])
def test_answer(runtime, status):
    r = runtime
    r.provider.generate.return_value = draft(status)
    resp = r.client.post(
        ASK,
        json={
            **BODY,
            "filters": {
                "visibility": "PRIVATE",
                "document_ids": [str(SOURCE.chunk.document_id)],
            },
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["answer_status"] == status and "[1]" in body["answer"]
    assert body["citations"][0]["chunk_id"] == str(SOURCE.chunk.chunk_id)
    assert body["citations"][0]["page_references"] == [1, 2]
    assert "content" not in body["citations"][0]
    query, actor = r.search.execute.await_args.args
    assert query.visibility == "PRIVATE" and query.document_ids == (
        SOURCE.chunk.document_id,
    )
    assert actor.user_id == r.actor.user_id
    for limiter in (r.general, r.limiter):
        limiter.check.assert_awaited_once_with(r.actor.tenant_id, r.actor.user_id)
    assert r.profile.await_count == 2


def test_empty_and_openapi(runtime):
    r = runtime
    r.search.execute.return_value = result()
    resp = r.client.post(ASK, json=BODY)
    assert resp.json()["answer_status"] == "INSUFFICIENT_EVIDENCE"
    r.provider.generate.assert_not_awaited()
    schema = r.client.get("/openapi.json").json()["paths"][ASK]["post"]
    assert "application/problem+json" in schema["responses"]["502"]["content"]


def test_invalid(runtime):
    for data in [
        {"query": "x"},
        {**BODY, "user_id": "x"},
        {**BODY, "evidence": []},
        {"question": " "},
        {"question": "x" * 257},
        {**BODY, "filters": {"document_ids": ["bad"]}},
    ]:
        assert runtime.client.post(ASK, json=data).status_code == 422
    runtime.search.execute.assert_not_awaited()


def test_guards(runtime):
    r = runtime
    for headers in [{"Origin": "https://other.invalid"}, {"X-CSRF-Token": "bad"}]:
        assert r.client.post(ASK, json=BODY, headers=headers).status_code == 403
    r.profile.return_value = Mock(context=replace(r.actor, must_change_password=True))
    assert r.client.post(ASK, json=BODY).json()["code"] == "PASSWORD_CHANGE_REQUIRED"
    r.profile.return_value = Mock(context=r.actor)
    r.limiter.check.side_effect = AuthError(429, "RATE_LIMITED", "Too many requests")
    assert r.client.post(ASK, json=BODY).status_code == 429
    r.profile.side_effect = AuthError(401, "UNAUTHORIZED", "Expired")
    assert r.client.post(ASK, json=BODY).status_code == 401
    r.search.execute.assert_not_awaited()


@pytest.mark.parametrize(
    "error,status,code",
    [
        (LLMError("private"), 503, "LLM_UNAVAILABLE"),
        (LLMTimeout("private"), 504, "LLM_TIMEOUT"),
        (None, 502, "ANSWER_VALIDATION_FAILED"),
    ],
)
def test_failure(runtime, error, status, code, caplog):
    r = runtime
    r.provider.generate.side_effect = error
    r.provider.generate.return_value = LLMResponse(text="private")
    resp = r.client.post(ASK, json=BODY)
    assert resp.status_code == status and resp.json()["code"] == code
    assert "private" not in resp.text + caplog.text
    assert r.provider.generate.await_count == (1 if error else 2)
    assert (
        r.client.post("/api/v1/knowledge/search", json={"query": "fixture"}).status_code
        == 200
    )


def test_revocation(runtime):
    r = runtime
    r.profile.side_effect = [
        Mock(context=r.actor),
        AuthError(401, "UNAUTHORIZED", "Expired"),
    ]
    resp = r.client.post(ASK, json=BODY)
    assert resp.status_code == 401 and "Allowed" not in resp.text
    r.profile.side_effect = None
    r.current.current.return_value = {}
    resp = r.client.post(ASK, json=BODY)
    assert resp.status_code == 403 and "Allowed" not in resp.text


def test_deadline(runtime, monkeypatch):
    released = []

    async def slow(request):
        try:
            await asyncio.Event().wait()
        finally:
            released.append(True)

    runtime.provider.generate.side_effect = slow
    monkeypatch.setattr(search_api, "SEARCH_DEADLINE_SECONDS", 0.1)
    resp = runtime.client.post(ASK, json=BODY)
    assert resp.status_code == 504 and resp.json()["code"] == "LLM_TIMEOUT"
    assert released


def test_lazy_provider(monkeypatch):
    events = []

    @asynccontextmanager
    async def open_fake(settings):
        events.append("open")
        if len(events) == 1:
            raise LLMError()
        try:
            yield Mock(generate=AsyncMock(return_value=draft()))
        finally:
            events.append("close")

    monkeypatch.setattr(llm, "open_llm", open_fake)

    async def run():
        async with AsyncExitStack() as stack:
            provider = llm.LazyLLM(stack)
            assert not events
            with pytest.raises(LLMError):
                await provider.generate(Mock())
            await asyncio.gather(provider.generate(Mock()), provider.generate(Mock()))
        assert events == ["open", "open", "close"]

    asyncio.run(run())
