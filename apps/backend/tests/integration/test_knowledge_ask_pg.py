"""Disposable PostgreSQL/Valkey HTTP verification, without local generation."""

import json
from unittest.mock import AsyncMock, Mock

import pytest
from test_auth_api import csrf_headers, login, seed_user
from test_database import ADMIN_OTHER_TENANT
from test_database import pytestmark as database_mark
from test_search_api import CharacterTokenizer, client_for, empty, install_fake
from test_vector_retrieval_pg import NEAREST
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.bootstrap import api
from contextops.modules.documents.bge_embedding import BGE_MODEL
from contextops.modules.retrieval.application import (
    RetrieveKeywordEvidence,
    RetrieveVectorEvidence,
)
from contextops.modules.retrieval.hybrid import RetrieveKnowledge
from contextops.modules.retrieval.postgres import (
    PostgresEvidenceRevalidator,
    PostgresKeywordRepository,
    PostgresVectorRepository,
)
from contextops.modules.retrieval.search import KnowledgeSearch
from contextops.shared.database import AuthorizationContext
from contextops.shared.llm.schemas import LLMResponse

pytestmark = database_mark
ASK = "/api/v1/knowledge/ask"
BODY = {"question": "forklift"}


def test_guards_and_rate(monkeypatch, inspector):
    service = Mock(execute=AsyncMock(return_value=empty()))
    install_fake(monkeypatch, service)
    actor = seed_user()
    with client_for() as client:
        assert client.post(ASK, json=BODY).status_code == 401
        login(client, seed_user(mandatory=True).email)
        assert (
            client.post(ASK, json=BODY, headers=csrf_headers(client)).json()["code"]
            == "PASSWORD_CHANGE_REQUIRED"
        )
        login(client, actor.email)
        headers = csrf_headers(client)
        assert client.post(ASK, json=BODY).status_code == 403
        service.execute.assert_not_awaited()
        for _ in range(10):
            assert (
                client.post(ASK, json=BODY, headers=headers).json()["answer_status"]
                == "INSUFFICIENT_EVIDENCE"
            )
        assert client.post(ASK, json=BODY, headers=headers).status_code == 429
        assert service.execute.await_count == 10
        inspector.execute(
            """UPDATE identity.sessions SET created_at=now()-interval '2 days',
            last_seen_at=now()-interval '2 days',expires_at=now()-interval '1 day'
            WHERE user_id=%s""",
            (actor.id,),
        )
        assert client.post(ASK, json=BODY, headers=headers).status_code == 401


@pytest.mark.parametrize(
    "race", ["session", "version", "delete", "repair-version", "repair-delete"]
)
def test_ask_restricted_scope_and_races(monkeypatch, corpus, inspector, race):
    actor = seed_user()
    document, version, chunk = corpus
    own = document(
        AuthorizationContext(actor.tenant_id, actor.id), visibility="PRIVATE"
    )
    active = version(own)
    allowed = chunk(active, content="forklift policy")
    other = version(own, number=2, active=False)
    chunk(other, content="forklift old")
    hidden = [
        document(visibility="PRIVATE"),
        document(ADMIN_OTHER_TENANT),
        document(deleted=True),
    ]
    for doc in hidden:
        chunk(version(doc), content="forklift hidden")

    async def open_search(settings, uow, resources):
        repo = PostgresEvidenceRevalidator(uow)
        embedder = Mock(identity=BGE_MODEL, embed_query=AsyncMock(return_value=NEAREST))
        hybrid = RetrieveKnowledge(
            RetrieveVectorEvidence(embedder, PostgresVectorRepository(uow)),
            RetrieveKeywordEvidence(PostgresKeywordRepository(uow)),
            repo,
        )
        return KnowledgeSearch(
            hybrid, repo, repo, CharacterTokenizer(), reranker_enabled=False
        )

    calls = []

    async def generate(request):
        calls.append(request)
        evidence = json.loads(request.messages[1].content)["evidence"]
        assert [e["chunk_id"] for e in evidence] == [str(allowed)]
        if race.startswith("repair-") and len(calls) == 2:
            return LLMResponse(text="invalid")
        if len(calls) >= 2:
            if race == "session":
                inspector.execute(
                    "UPDATE identity.sessions SET revoked_at=now() WHERE user_id=%s",
                    (actor.id,),
                )
            elif race.endswith("version"):
                inspector.execute(
                    "UPDATE knowledge.documents SET active_version_id=%s WHERE id=%s",
                    (other[2], own[0]),
                )
            else:
                inspector.execute(
                    "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s",
                    (own[0],),
                )
        key = evidence[0]["evidence_id"]
        return LLMResponse(
            text=json.dumps(
                {
                    "answer_status": "ANSWERED",
                    "answer": f"Policy [{key}]",
                    "citations": [key],
                }
            )
        )

    monkeypatch.setattr(api, "open_knowledge_search", open_search)
    monkeypatch.setattr(api, "LazyLLM", lambda resources: Mock(generate=generate))
    with client_for() as client:
        login(client, actor.email)
        headers = csrf_headers(client)
        response = client.post(
            ASK,
            headers=headers,
            json={**BODY, "filters": {"document_ids": [str(doc[0]) for doc in hidden]}},
        )
        assert response.json()["answer_status"] == "INSUFFICIENT_EVIDENCE"
        assert not calls
        response = client.post(ASK, headers=headers, json=BODY)
        assert response.status_code == 200, response.text
        assert response.json()["citations"][0]["document_version_id"] == str(active[2])
        response = client.post(ASK, headers=headers, json=BODY)
        assert response.status_code == (401 if race == "session" else 403)
        assert "Policy" not in response.text and "citations" not in response.json()
        assert len(calls) == (3 if race.startswith("repair-") else 2)
