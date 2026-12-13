import asyncio
import os
from dataclasses import replace
from pathlib import Path
from secrets import token_urlsafe
from threading import Event
from time import perf_counter
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from test_auth_api import ORIGIN, csrf_headers, login, seed_user
from test_database import ADMIN_OTHER_TENANT
from test_database import pytestmark as database_mark
from test_vector_retrieval_pg import NEAREST, ORTHOGONAL
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.bootstrap import api
from contextops.bootstrap import retrieval as runtime
from contextops.modules.documents import bge_embedding as bge
from contextops.modules.retrieval import minilm, search_api
from contextops.modules.retrieval.application import (
    RetrievalAccessDenied,
    RetrieveKeywordEvidence,
    RetrieveVectorEvidence,
)
from contextops.modules.retrieval.domain import (
    ChunkEvidence,
    RetrievalMode,
    RetrievalWarning,
)
from contextops.modules.retrieval.evidence import (
    EvidenceItem,
    EvidenceKind,
    EvidenceResult,
)
from contextops.modules.retrieval.hybrid import RetrievalUnavailable, RetrieveKnowledge
from contextops.modules.retrieval.postgres import (
    PostgresEvidenceRevalidator,
    PostgresKeywordRepository,
    PostgresVectorRepository,
)
from contextops.modules.retrieval.reranking import RerankerIntegrityError
from contextops.modules.retrieval.search import KnowledgeSearch
from contextops.shared.config import Settings
from contextops.shared.database import AuthorizationContext
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode

pytestmark = database_mark
SEARCH = "/api/v1/knowledge/search"


def client_for(**settings):
    configured = Settings(
        auth_tenant_slug="security-a",
        auth_csrf_secret=SecretStr(token_urlsafe(48)),
        auth_allowed_origins=[ORIGIN],
        retrieval_enabled=True,
        retrieval_bge_models_root=Path(settings.pop("bge_root", "/fixture/bge")),
        **settings,
    )
    return TestClient(
        api.create_app(configured), base_url=ORIGIN, client=("198.51.100.102", 50000)
    )


def install_fake(monkeypatch, service):
    async def open_fake(*_):
        return service

    monkeypatch.setattr(api, "open_knowledge_search", open_fake)


def empty():
    return EvidenceResult(
        (),
        "",
        0,
        RetrievalMode.KEYWORD_ONLY,
        (RetrievalWarning.VECTOR_UNAVAILABLE,),
        False,
    )


def test_search_auth_csrf_schema_forwarding_and_response(monkeypatch):
    actor = seed_user()
    chunk = ChunkEvidence(
        uuid4(),
        uuid4(),
        uuid4(),
        "Fixture",
        "Source text",
        "Heading",
        ("Heading",),
        (),
        1,
    )
    item = EvidenceItem(chunk, EvidenceKind.NEIGHBOR, uuid4())
    service = Mock(execute=AsyncMock(return_value=replace(empty(), items=(item,))))
    install_fake(monkeypatch, service)
    with client_for() as client:
        schema = client.get("/openapi.json").json()["paths"][SEARCH]["post"]
        assert "application/problem+json" in schema["responses"]["422"]["content"]
        assert client.post(SEARCH, json={"query": "fixture"}).status_code == 401
        login(client, actor.email)
        headers = csrf_headers(client)
        for rejected in (
            client.post(SEARCH, headers={"Origin": ORIGIN}, json={"query": "fixture"}),
            client.post(
                SEARCH,
                headers={**headers, "Origin": "https://other.invalid"},
                json={"query": "fixture"},
            ),
        ):
            assert rejected.status_code == 403
        bad = [
            {"query": ""},
            {"query": " "},
            {"query": "a" * 2001},
            {"query": "fixture", "top_k": 21},
            {"query": "fixture", "top_k": True},
            {"query": "fixture", "filters": {"document_ids": [str(uuid4())] * 51}},
        ]
        for payload in bad:
            response = client.post(SEARCH, headers=headers, json=payload)
            assert (
                response.status_code == 422
                and response.json()["code"] == "VALIDATION_ERROR"
            )
        service.execute.assert_not_awaited()
        response = client.post(
            SEARCH,
            headers=headers,
            json={
                "query": "fixture",
                "filters": {
                    "visibility": "PRIVATE",
                    "document_ids": [str(chunk.document_id)],
                },
            },
        )
        assert (
            response.status_code == 200
            and response.headers["cache-control"] == "no-store"
        )
        assert response.json() == {
            "query": "fixture",
            "retrieval_mode": "KEYWORD_ONLY",
            "reranked": False,
            "warnings": ["VECTOR_UNAVAILABLE"],
            "results": [
                {
                    "chunk_id": str(chunk.chunk_id),
                    "document_id": str(chunk.document_id),
                    "document_version_id": str(chunk.version_id),
                    "document_name": "Fixture",
                    "section_path": ["Heading"],
                    "page_references": [],
                    "content": "Source text",
                    "rank": 1,
                    "scores": dict.fromkeys(
                        (
                            "vector_similarity",
                            "keyword_score",
                            "rrf_score",
                            "reranker_score",
                        )
                    ),
                }
            ],
        }
        (query, caller), kwargs = service.execute.call_args
        assert kwargs == {"top_k": 5}
        assert (
            query.document_ids == (chunk.document_id,) and query.visibility == "PRIVATE"
        )
        assert caller == AuthorizationContext(actor.tenant_id, actor.id)


def test_search_password_rate_limit_and_safe_errors(monkeypatch):
    actor = seed_user()
    mandatory = seed_user(mandatory=True)
    service = Mock(execute=AsyncMock(return_value=empty()))
    install_fake(monkeypatch, service)
    with client_for() as client:
        login(client, mandatory.email)
        response = client.post(
            SEARCH, headers=csrf_headers(client), json={"query": "fixture"}
        )
        assert (
            response.status_code == 403
            and response.json()["code"] == "PASSWORD_CHANGE_REQUIRED"
        )
        service.execute.assert_not_awaited()
        login(client, actor.email)
        headers = csrf_headers(client)
        for error, status, code in (
            (RetrievalUnavailable("PRIVATE"), 503, "RETRIEVAL_UNAVAILABLE"),
            (RetrievalAccessDenied("PRIVATE"), 403, "FORBIDDEN"),
            (ValueError("PRIVATE"), 500, "INTERNAL_ERROR"),
            (
                EmbeddingError(EmbeddingErrorCode.INPUT_TOO_LARGE),
                422,
                "VALIDATION_ERROR",
            ),
        ):
            service.execute.side_effect = error
            response = client.post(SEARCH, headers=headers, json={"query": "fixture"})
            assert response.status_code == status and response.json()["code"] == code
            assert "PRIVATE" not in response.text
        service.execute.side_effect = None
        for _ in range(26):
            assert (
                client.post(SEARCH, headers=headers, json={"query": "fixture"}).json()[
                    "results"
                ]
                == []
            )
        response = client.post(SEARCH, headers=headers, json={"query": "fixture"})
        assert response.status_code == 429 and response.headers["retry-after"] == "60"
        assert service.execute.await_count == 30


def test_search_deadline_cancels_service(monkeypatch):
    actor = seed_user()
    released = Event()

    async def slow(*_, **__):
        try:
            await asyncio.Future()
        finally:
            released.set()

    install_fake(monkeypatch, Mock(execute=slow))
    monkeypatch.setattr(search_api, "SEARCH_DEADLINE_SECONDS", 0.5)
    with client_for() as client:
        login(client, actor.email)
        response = client.post(
            SEARCH, headers=csrf_headers(client), json={"query": "fixture"}
        )
        assert (
            response.status_code == 504
            and response.json()["code"] == "RETRIEVAL_TIMEOUT"
        )
        assert released.is_set()


def test_search_rechecks_session_before_return(monkeypatch, inspector):
    actor = seed_user()

    async def revoke(*_, **__):
        inspector.execute(
            "UPDATE identity.sessions SET revoked_at=now() WHERE user_id=%s",
            (actor.id,),
        )
        return empty()

    install_fake(monkeypatch, Mock(execute=revoke))
    with client_for() as client:
        login(client, actor.email)
        response = client.post(
            SEARCH, headers=csrf_headers(client), json={"query": "fixture"}
        )
        assert response.status_code == 401
        assert "results" not in response.json()


class CharacterTokenizer:
    def count(self, text, *, special_tokens=False):
        return len(text)


def test_http_authorization_and_final_neighbor_revalidation(
    monkeypatch, corpus, inspector
):
    actor = seed_user()
    owner = AuthorizationContext(actor.tenant_id, actor.id)
    document, version, chunk = corpus
    own = document(owner, visibility="PRIVATE")
    own_version = version(own)
    anchor = chunk(own_version, position=1, content="Forklift brakes")
    neighbor = chunk(own_version, position=2, content="Examine the tires.")
    company = document()
    active = version(company)
    company_chunk = chunk(active, ORTHOGONAL, content="Forklift forks")
    chunk(version(company, number=2, status="FAILED", active=False), heading="Forklift")
    chunk(
        version(company, number=3, status="SUPERSEDED", active=False),
        heading="Forklift",
    )
    chunk(
        version(company, number=4, status="PROCESSING", active=False),
        heading="Forklift",
    )
    private = document(visibility="PRIVATE")
    foreign = document(ADMIN_OTHER_TENANT)
    deleted = document(deleted=True)
    for doc in (private, foreign, deleted):
        chunk(version(doc), heading="Forklift")
    race = False

    async def open_fake(settings, uow, resources):
        repo = PostgresEvidenceRevalidator(uow)
        embedder = Mock(
            identity=bge.BGE_MODEL, embed_query=AsyncMock(return_value=NEAREST)
        )
        hybrid = RetrieveKnowledge(
            RetrieveVectorEvidence(embedder, PostgresVectorRepository(uow)),
            RetrieveKeywordEvidence(PostgresKeywordRepository(uow)),
            repo,
        )

        async def current(query, context, ids):
            if race and neighbor in ids:
                inspector.execute(
                    "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s",
                    (own[0],),
                )
            return await repo.current(query, context, ids)

        return KnowledgeSearch(
            hybrid,
            repo,
            Mock(current=current),
            CharacterTokenizer(),
            reranker_enabled=False,
        )

    monkeypatch.setattr(api, "open_knowledge_search", open_fake)
    with client_for() as client:
        login(client, actor.email)
        headers = csrf_headers(client)

        def search(**fields):
            response = client.post(
                SEARCH, headers=headers, json={"query": "forklift", **fields}
            )
            assert response.status_code == 200, response.text
            return response.json()["results"]

        assert {row["chunk_id"] for row in search()} == {
            str(anchor),
            str(neighbor),
            str(company_chunk),
        }
        assert [
            row["chunk_id"]
            for row in search(top_k=1, filters={"visibility": "COMPANY"})
        ] == [str(company_chunk)]
        assert (
            search(
                filters={
                    "document_ids": [str(private[0]), str(foreign[0]), str(deleted[0])]
                }
            )
            == []
        )
        assert str(neighbor) in {
            row["chunk_id"] for row in search(filters={"visibility": "PRIVATE"})
        }
        race = True
        assert [row["chunk_id"] for row in search()] == [str(company_chunk)]


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_SEARCH_MODELS"),
    reason="requires approved offline search artifacts",
)
def test_warm_offline_search_and_startup_failure_policies(
    corpus, inspector, monkeypatch
):
    root = Path(os.environ["CONTEXTOPS_SEARCH_MODELS"])
    actor = seed_user()
    document, version, chunk = corpus
    relevant_text = "Before operating the forklift, inspect brakes, tires, and forks."
    relevant = chunk(
        version(document()), heading="Forklift inspection", content=relevant_text
    )
    unrelated_text = "Astronomers observe distant planets."
    unrelated = chunk(
        version(document()), ORTHOGONAL, heading="Astronomy", content=unrelated_text
    )
    loads = []
    models = []

    def make_bge(directory, *, tokenizer):
        def load(path, threads):
            loads.append("bge")
            return bge._load_backend(path, threads, tokenizer=tokenizer)

        adapter = bge.BgeEmbedding(directory, loader=load)
        models.append(adapter)
        return adapter

    def make_minilm(directory):
        def load(path, threads):
            loads.append("minilm")
            return minilm._load_backend(path, threads)

        return minilm.MiniLMReranker(directory, loader=load)

    monkeypatch.setattr(runtime, "BgeEmbedding", make_bge)
    monkeypatch.setattr(runtime, "MiniLMReranker", make_minilm)
    start = perf_counter()
    with client_for(
        bge_root=root / "bge",
        retrieval_rerank_enabled=True,
        retrieval_minilm_models_root=root / "minilm",
    ) as client:
        startup = perf_counter() - start
        assert loads == ["bge", "minilm"]
        embeddings = client.portal.call(
            models[0].embed_documents,
            [
                "Forklift inspection\n\n" + relevant_text,
                "Astronomy\n\n" + unrelated_text,
            ],
        )
        for chunk_id, embedding in zip((relevant, unrelated), embeddings, strict=True):
            inspector.execute(
                "UPDATE knowledge.document_chunks SET embedding=public.array_to_vector(CAST(%s AS real[]), 384, false) WHERE id=%s",
                (list(embedding), chunk_id),
            )
        login(client, actor.email)
        headers = csrf_headers(client)
        rejected = client.post(SEARCH, headers=headers, json={"query": "a " * 520})
        assert rejected.status_code == 422
        timings = []
        for _ in range(2):
            elapsed = perf_counter()
            response = client.post(
                SEARCH,
                headers=headers,
                json={"query": "forklift inspection", "top_k": 2},
            )
            timings.append((perf_counter() - elapsed) * 1000)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["retrieval_mode"] == "HYBRID" and result["reranked"]
            assert result["warnings"] == []
            assert result["results"][0]["chunk_id"] == str(relevant)
            assert result["results"][0]["scores"]["reranker_score"] is not None
        assert loads == ["bge", "minilm"]
    peak = int(Path("/sys/fs/cgroup/memory.peak").read_text()) / 1024**2
    print(
        f"Search fixture: 2 indexed chunks, warm-up/startup {startup:.2f}s, warm HTTP {timings}, peak {peak:.1f} MiB"
    )

    with client_for(
        bge_root=root / "tokenizer-only",
        retrieval_rerank_enabled=True,
        retrieval_minilm_models_root=root / "missing",
    ) as client:
        login(client, actor.email)
        response = client.post(
            SEARCH, headers=csrf_headers(client), json={"query": "forklift"}
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["retrieval_mode"] == "KEYWORD_ONLY" and not result["reranked"]
        assert result["warnings"] == ["VECTOR_UNAVAILABLE", "RERANKER_UNAVAILABLE"]
        assert [hit["chunk_id"] for hit in result["results"]] == [str(relevant)]

    with (
        pytest.raises(RuntimeError, match="tokenizer is missing"),
        client_for(bge_root=root / "missing"),
    ):
        pass
    with (
        pytest.raises(EmbeddingError, match="INTEGRITY"),
        client_for(bge_root=root / "corrupt"),
    ):
        pass
    with (
        pytest.raises(RerankerIntegrityError, match="checksum mismatch"),
        client_for(
            bge_root=root / "tokenizer-only",
            retrieval_rerank_enabled=True,
            retrieval_minilm_models_root=root / "corrupt",
        ),
    ):
        pass
