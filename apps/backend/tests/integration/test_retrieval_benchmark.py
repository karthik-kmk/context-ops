import json
import math
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from time import perf_counter
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from retrieval_corpus_v1 import BENCHMARK_SUFFIX, POLICIES, QUERIES
from sqlalchemy import text
from test_auth_api import AUTH, ORIGIN, seed_user
from test_database import EMPLOYEE_A, database
from test_database import pytestmark as database_mark
from test_retrieval_evaluation import insert_chunk
from test_search_api import SEARCH, client_for
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.bootstrap import retrieval
from contextops.modules.documents.bge_embedding import BGE_MODEL, BgeEmbedding
from contextops.modules.documents.bge_tokenizer import BgeTokenizer
from contextops.modules.identity.auth import session_digest
from contextops.modules.retrieval.domain import HybridQuery
from contextops.modules.retrieval.postgres import (
    _KEYWORD_SEARCH,
    _SEARCH,
    _scope_params,
)

pytestmark = [
    database_mark,
    pytest.mark.skipif(
        not os.getenv("CONTEXTOPS_BENCHMARK_MODELS"),
        reason="requires approved offline models and the disposable load fixture",
    ),
]


def session_headers(client, inspector):
    user = seed_user()
    token = token_urlsafe(32)
    now = datetime.now(UTC)
    inspector.execute(
        """
        INSERT INTO identity.sessions
          (id, tenant_id, user_id, token_hash, created_at, last_seen_at, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            uuid4(),
            user.tenant_id,
            user.id,
            session_digest(token),
            now,
            now,
            now + timedelta(hours=1),
        ),
    )
    cookie = f"contextops_session={token}"
    response = client.get(f"{AUTH}/csrf", headers={"Cookie": cookie})
    response.raise_for_status()
    csrf = response.json()["csrf_token"]
    return {
        "Cookie": f"{cookie}; contextops_csrf={csrf}",
        "Origin": ORIGIN,
        "X-CSRF-Token": csrf,
    }


def add_copies(inspector, template, start, stop):
    inspector.execute(
        """
        INSERT INTO knowledge.document_chunks
          (id, document_id, tenant_id, document_version_id, position, content,
           section_path, section_heading, page_references, token_count,
           embedding_input_token_count, content_hash, embedding)
        SELECT md5(c.id::text || ':' || copies.position)::uuid,
               c.document_id, c.tenant_id, c.document_version_id, copies.position, c.content,
               c.section_path, c.section_heading, c.page_references, c.token_count,
               c.embedding_input_token_count, c.content_hash, c.embedding
        FROM knowledge.document_chunks AS c
        CROSS JOIN generate_series(CAST(%s AS integer), CAST(%s AS integer)) AS copies(position)
        WHERE c.id = %s
        """,
        (start, stop, template),
    )


def percentile(samples, percent):
    return sorted(samples)[math.ceil(len(samples) * percent / 100) - 1]


async def plans(documents, model):
    query = HybridQuery(
        '"incident commander"', document_ids=tuple(documents)
    ).branch_query
    vector = await model.embed_query(query.text)
    common = _scope_params(query, EMPLOYEE_A)
    cases = {
        "fts": (_KEYWORD_SEARCH, {**common, "keyword": query.text}),
        "vector": (
            _SEARCH,
            {
                **common,
                "vector": "[" + ",".join(map(str, vector)) + "]",
                "model": BGE_MODEL.name,
                "revision": BGE_MODEL.revision,
                "dimensions": BGE_MODEL.dimensions,
            },
        ),
    }
    async with database() as uow, uow.authenticated(EMPLOYEE_A) as session:
        for label, (sql, params) in cases.items():
            plan = await session.scalars(
                text("EXPLAIN (ANALYZE, BUFFERS) " + str(sql)), params
            )
            print(f"RETRIEVAL_PLAN {label}\n" + "\n".join(plan))


def test_offline_http_benchmark(corpus, inspector, monkeypatch):
    root = Path(os.environ["CONTEXTOPS_BENCHMARK_MODELS"])
    document, version, _ = corpus
    documents, templates, models = [], [], []

    def capture(directory, **kwargs):
        model = BgeEmbedding(directory, **kwargs)
        models.append(model)
        return model

    monkeypatch.setattr(retrieval, "BgeEmbedding", capture)
    content = [
        (heading, paragraph + " " + BENCHMARK_SUFFIX)
        for key, (heading, paragraph) in POLICIES.items()
        if key not in {"private", "foreign"}
    ]
    tokenizer = BgeTokenizer(root / "bge" / "tokenizer.json")
    mix = tuple(
        query
        for query in QUERIES
        if query.category
        in {
            "paraphrase",
            "identifier",
            "phrase",
            "multi-topic",
            "no-answer",
        }
    )
    start = perf_counter()
    with client_for(
        bge_root=root / "bge",
        retrieval_rerank_enabled=True,
        retrieval_minilm_models_root=root / "minilm",
    ) as client:
        startup = perf_counter() - start
        assert len(models) == 1 and client.portal is not None
        vectors = client.portal.call(
            models[0].embed_documents, [f"{h}\n\n{c}" for h, c in content]
        )
        for (heading, paragraph), vector in zip(content, vectors, strict=True):
            edition = version(document())
            key = uuid5(NAMESPACE_URL, f"contextops-benchmark-v1/{heading}")
            insert_chunk(inspector, edition, key, heading, paragraph, vector, tokenizer)
            documents.append(edition[0])
            templates.append(key)

        counts = [1] * len(templates)
        for size in (5000, 25000):
            quotient, remainder = divmod(size, len(templates))
            with inspector.transaction():
                for index, template in enumerate(templates):
                    target = quotient + (index < remainder)
                    add_copies(inspector, template, counts[index], target - 1)
                    counts[index] = target
            inspector.execute("ANALYZE knowledge.document_chunks")
            client.portal.call(plans, documents, models[0])
            for concurrency in (1, 4):
                callers = [session_headers(client, inspector) for _ in range(4)]

                def request(index):
                    start = perf_counter()
                    response = client.post(
                        SEARCH,
                        headers=callers[index % len(callers)],
                        json={
                            "query": mix[index % len(mix)].text,
                            "top_k": 5,
                            "filters": {
                                "document_ids": [str(key) for key in documents]
                            },
                        },
                    )
                    elapsed = 1000 * (perf_counter() - start)
                    return elapsed, response.status_code, response.json()

                with ThreadPoolExecutor(max_workers=concurrency) as executor:
                    samples = list(executor.map(request, range(100)))
                successful = [
                    elapsed for elapsed, status, _ in samples if status == 200
                ]
                stats = {
                    "chunks": size,
                    "concurrency": concurrency,
                    "samples": len(samples),
                    "statuses": dict(Counter(status for _, status, _ in samples)),
                    "warnings": dict(
                        Counter(
                            warning
                            for _, _, body in samples
                            for warning in body.get("warnings", [])
                        )
                    ),
                    "reranked": sum(
                        body.get("reranked", False) for _, _, body in samples
                    ),
                    "startup_seconds": startup,
                    "chunk_tokens": [tokenizer.count(c) for _, c in content],
                    "peak_mib": int(Path("/sys/fs/cgroup/memory.peak").read_text())
                    / 1024**2,
                    "cpus": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                    "memory_limit_bytes": Path("/sys/fs/cgroup/memory.max")
                    .read_text()
                    .strip(),
                    "p_ms": {p: percentile(successful, p) for p in (50, 95, 99)}
                    if successful
                    else {},
                }
                print("RETRIEVAL_HTTP " + json.dumps(stats, sort_keys=True))
                assert len(successful) == len(samples)
                assert all(
                    row["document_id"] in {str(key) for key in documents}
                    for _, _, body in samples
                    for row in body["results"]
                )
