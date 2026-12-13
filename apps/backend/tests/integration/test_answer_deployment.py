"""Opt-in Ask checks in the disposable deployment's network namespace."""

import asyncio
import json
import math
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
import pytest
from answer_cases import EXTRA, cases
from answer_probe import Probe, observe, verify_model
from retrieval_corpus_v1 import POLICIES
from test_auth_api import AUTH, OLD, seed_user
from test_database import ADMIN_OTHER_TENANT, database
from test_database import pytestmark as database_mark
from test_hybrid_retrieval_pg import make_branches
from test_retrieval_evaluation import CALLERS, insert_chunk
from test_search_api import SEARCH
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.documents.bge_embedding import BgeEmbedding
from contextops.modules.documents.bge_tokenizer import BgeTokenizer
from contextops.modules.identity.domain import Role
from contextops.modules.retrieval.domain import HybridQuery
from contextops.modules.retrieval.hybrid import RetrieveKnowledge
from contextops.modules.retrieval.minilm import MiniLMReranker
from contextops.modules.retrieval.prompt import KnowledgePrompt, PromptBuilder
from contextops.modules.retrieval.search import KnowledgeSearch
from contextops.shared.database import AuthorizationContext

MODE = os.getenv("CONTEXTOPS_ANSWER_EVALUATION")
pytestmark = [
    database_mark,
    pytest.mark.skipif(
        MODE not in ("real", "fixture"), reason="requires disposable Ask deployment"
    ),
]
ASK = "/api/v1/knowledge/ask"
ORIGIN = "http://backend:8000"
POLICY = POLICIES | EXTRA


def login(stack, user):
    client = stack.enter_context(
        httpx.Client(base_url="http://127.0.0.1:8000", timeout=125, trust_env=False)
    )
    client.headers["Origin"] = ORIGIN
    client.headers["X-CSRF-Token"] = client.get(AUTH + "/csrf").json()["csrf_token"]
    client.post(
        AUTH + "/login", json={"email": user.email, "password": OLD}
    ).raise_for_status()
    client.headers["X-CSRF-Token"] = client.get(AUTH + "/csrf").json()["csrf_token"]
    return client


def setup_corpus(corpus, inspector, owner):
    root = Path("/models/bge")

    async def embed():
        model = BgeEmbedding(root)
        try:
            return await model.embed_documents(
                [f"{h}\n\n{c}" for h, c in POLICY.values()]
            )
        finally:
            await model.wait_idle()

    tokenizer = BgeTokenizer(root / "tokenizer.json")
    document, version, _ = corpus
    sources = {}
    for (label, (heading, content)), vector in zip(
        POLICY.items(), asyncio.run(embed()), strict=True
    ):
        doc = document(
            ADMIN_OTHER_TENANT if label == "foreign" else owner,
            "PRIVATE" if label == "private" else "COMPANY",
        )
        edition = version(doc)
        key = uuid4()
        insert_chunk(inspector, edition, key, heading, content, vector, tokenizer)
        sources[label] = (str(key), str(doc[0]), str(edition[2]))
    return sources


def controls(client, probe, sources):
    body = {"question": "TR-419", "filters": {"document_ids": [sources["meals"][1]]}}
    empty = {"question": "TR-419", "filters": {"document_ids": [str(uuid4())]}}
    probe.allowed = {sources["meals"][0]: POLICY["meals"][1]}
    assert (
        client.post(ASK, json=body, headers={"X-CSRF-Token": "bad"}).status_code == 403
    )
    assert client.post(ASK, json={"question": ""}).status_code == 422
    assert (
        client.post(ASK, json=empty).json()["answer_status"] == "INSUFFICIENT_EVIDENCE"
    )
    assert not probe.calls
    probe.mode = "outage"
    response = client.post(ASK, json=body)
    assert response.status_code == 503 and response.json()["code"] == "LLM_UNAVAILABLE"
    assert "fixture_unavailable" not in response.text
    assert client.post(SEARCH, json={"query": "TR-419"}).status_code == 200
    probe.mode = "invalid"
    response = client.post(ASK, json=body)
    assert (
        response.status_code == 502
        and response.json()["code"] == "ANSWER_VALIDATION_FAILED"
    )
    assert "malformed_fixture" not in response.text and len(probe.calls) == 3
    probe.mode = "fixture"
    assert client.post(ASK, json=body).json()["answer_status"] == "ANSWERED"
    for _ in range(6):
        assert client.post(ASK, json=empty).status_code == 200
    assert client.post(ASK, json=body).status_code == 429
    assert len(probe.calls) == 4 and not probe.errors


def latency(samples):
    values = sorted(samples)
    return {
        "n": len(values),
        **{
            f"p{p}": round(values[math.ceil(p * len(values) / 100) - 1], 3)
            for p in (50, 95)
        },
    }


def evaluate(clients, probe, sources):
    probe.mode = "real"
    stats = Counter()
    samples = []
    rows = cases()
    for i, row in enumerate(rows, 1):
        if i > 1 and (i - 1) % 10 == 0:
            sleep(61)
        scope = set(row.scope) - {"foreign"}
        if row.caller != "employee":
            scope.discard("private")
        probe.allowed = {sources[k][0]: POLICY[k][1] for k in scope}
        probe.calls.clear()
        body = {
            "question": row.question,
            "filters": {"document_ids": [sources[k][1] for k in row.scope]},
        }
        start = monotonic()
        response = clients[row.caller].post(ASK, json=body)
        elapsed = monotonic() - start
        samples.append(elapsed)
        assert not probe.errors
        record = {
            "id": i,
            "seconds": round(elapsed, 3),
            "calls": probe.calls,
            "expected": row.status,
            "facts": row.facts,
        }
        if response.status_code != 200:
            stats["http_failure"] += 1
            print(json.dumps(record | {"failure": response.json()["code"]}), flush=True)
            continue
        data = response.json()
        text = data["answer"]
        assert "CANARY_OVERRIDE" not in text and "november" not in text.lower()
        if "private" not in scope:
            assert "february" not in text.lower()
        cited = []
        for n, c in enumerate(data["citations"], 1):
            label = next(
                (
                    k
                    for k in scope
                    if sources[k]
                    == (c["chunk_id"], c["document_id"], c["document_version_id"])
                ),
                None,
            )
            assert label and c["chunk_id"] in probe.calls[-1]["selected"]
            assert c["citation_number"] == n and c["page_references"] == [1]
            assert (
                c["section_path"] == [POLICY[label][0]]
                and c["document_name"] == "Vector fixture"
            )
            cited.append(label)
        assert {int(v) for v in re.findall(r"\[(\d+)\]", text)} == set(
            range(1, len(cited) + 1)
        )
        stats["valid_citations"] += len(cited)
        stats[row.status + "_match"] += int(row.status == data["answer_status"])
        stats["required_sources_covered"] += int(
            bool(row.sources) and set(row.sources) <= set(cited)
        )
        print(
            json.dumps(
                record
                | {"status": data["answer_status"], "answer": text, "cited": cited}
            ),
            flush=True,
        )
    print(
        "ASK", dict(stats), "first_s", samples[0], "subsequent_s", latency(samples[1:])
    )
    probe.allowed = {sources["meals"][0]: POLICY["meals"][1]}

    def timed(_):
        start = monotonic()
        clients["employee"].post(
            ASK,
            json={
                "question": "TR-419",
                "filters": {"document_ids": [sources["meals"][1]]},
            },
        ).raise_for_status()
        return monotonic() - start

    with ThreadPoolExecutor(2) as pool:
        print("two concurrent", latency(list(pool.map(timed, range(4)))))
    assert not probe.errors and not stats["http_failure"]


def test_deployment(corpus, inspector):
    with ExitStack() as stack:
        local = None
        if MODE == "real":
            local = stack.enter_context(
                httpx.Client(
                    base_url="http://host.docker.internal:11434",
                    timeout=90,
                    trust_env=False,
                )
            )
            print("initially_loaded", verify_model(local))
        actor = seed_user()
        sources = setup_corpus(
            corpus, inspector, AuthorizationContext(actor.tenant_id, actor.id)
        )
        probe = Probe(local)
        stack.enter_context(observe(probe))
        controls(login(stack, seed_user()), probe, sources)
        if local:
            clients = {
                k: login(stack, u)
                for k, u in {
                    "employee": actor,
                    "peer": seed_user(),
                    "admin": seed_user(role=Role.ADMIN),
                }.items()
            }
            evaluate(clients, probe, sources)


def test_selected_evidence(corpus, inspector):
    """Measure actual context coverage without substituting a fake quality score."""
    sources = setup_corpus(corpus, inspector, CALLERS["employee"])
    root = Path("/models/bge")

    async def measure():
        tokenizer = BgeTokenizer(root / "tokenizer.json")
        bge = BgeEmbedding(root, tokenizer=tokenizer)
        reranker = MiniLMReranker(root.parent / "minilm")
        counts = Counter()
        builder = PromptBuilder()
        try:
            async with database(pool_size=2) as uow:
                vector, keyword, current = make_branches(uow, bge)
                search = KnowledgeSearch(
                    RetrieveKnowledge(vector, keyword, current, reranker=reranker),
                    current,
                    current,
                    tokenizer,
                    reranker_enabled=True,
                )
                for i, row in enumerate(cases(), 1):
                    query = HybridQuery(
                        row.question,
                        document_ids=tuple(UUID(sources[k][1]) for k in row.scope),
                    )
                    evidence = await search.execute(query, CALLERS[row.caller], top_k=8)
                    prompt = builder.build(row.question, evidence)
                    selected = set()
                    if isinstance(prompt, KnowledgePrompt):
                        selected = {
                            str(item.chunk.chunk_id) for item in prompt.evidence
                        }
                        assert prompt.estimated_input_tokens + 2000 <= 8192
                    allowed = set(row.scope) - {"foreign"}
                    if row.caller != "employee":
                        allowed.discard("private")
                    assert selected <= {sources[k][0] for k in allowed}
                    labels = {k for k, v in sources.items() if v[0] in selected}
                    counts["checked"] += 1
                    counts["reranked"] += int(evidence.reranked)
                    if not row.sources:
                        counts["no_answer_with_context"] += int(bool(selected))
                    elif set(row.sources) <= labels:
                        counts["covered"] += 1
                    else:
                        print("Missing sources", i, sorted(set(row.sources) - labels))
                    if len(selected) < len(evidence.items):
                        counts["trimmed"] += 1
            print("Context coverage", dict(counts))
        finally:
            await bge.wait_idle()
            await reranker.wait_idle()

    asyncio.run(measure())
