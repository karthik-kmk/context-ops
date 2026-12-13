import asyncio
import json
import math
import os
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import mean
from uuid import NAMESPACE_URL, uuid5

import pytest
from retrieval_corpus_v1 import POLICIES, QUERIES
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database
from test_database import pytestmark as database_mark
from test_hybrid_retrieval_pg import make_branches
from test_vector_retrieval_pg import ADMIN
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.documents.bge_embedding import BgeEmbedding
from contextops.modules.documents.bge_tokenizer import BgeTokenizer
from contextops.modules.retrieval.domain import HybridQuery
from contextops.modules.retrieval.evidence import AssembleEvidence, EvidenceLimits
from contextops.modules.retrieval.hybrid import RetrieveKnowledge, fuse
from contextops.modules.retrieval.minilm import MiniLMReranker

pytestmark = [
    database_mark,
    pytest.mark.skipif(
        not os.getenv("CONTEXTOPS_EVALUATION_MODELS"),
        reason="requires the approved offline evaluation models",
    ),
]

CALLERS = {"employee": EMPLOYEE_A, "peer": EMPLOYEE_B, "admin": ADMIN}


def insert_chunk(inspector, edition, key, heading, content, vector, tokenizer):
    inspector.execute(
        """
        INSERT INTO knowledge.document_chunks
          (id, document_id, tenant_id, document_version_id, position, content,
           section_path, section_heading, page_references, token_count,
           embedding_input_token_count, content_hash, embedding)
        VALUES (%s, %s, %s, %s, 0, %s, ARRAY[%s], %s, ARRAY[1], %s, %s, %s,
                public.array_to_vector(CAST(%s AS real[]), 384, false))
        """,
        (
            key,
            *edition,
            content,
            heading,
            heading,
            tokenizer.count(content),
            tokenizer.count(f"{heading}\n\n{content}", special_tokens=True),
            sha256(content.encode()).digest(),
            list(vector),
        ),
    )


def discounted_gain(grades):
    return sum(
        (2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(grades, 1)
    )


def metrics(ranking, grades):
    relevant = set(grades)
    ideal = sorted(grades.values(), reverse=True)
    return {
        **{
            f"recall@{k}": len(relevant.intersection(ranking[:k])) / len(relevant)
            for k in (5, 10, 20)
        },
        "mrr@20": next(
            (1 / rank for rank, chunk in enumerate(ranking, 1) if chunk in relevant), 0
        ),
        **{
            f"ndcg@{k}": discounted_gain(
                [grades.get(chunk, 0) for chunk in ranking[:k]]
            )
            / discounted_gain(ideal[:k])
            for k in (5, 10)
        },
    }


def test_offline_retrieval_quality(corpus, inspector):
    root = Path(os.environ["CONTEXTOPS_EVALUATION_MODELS"])
    document, version, _ = corpus
    by_id = {
        uuid5(NAMESPACE_URL, f"contextops-eval-v1/{label}"): label for label in POLICIES
    }
    assert 50 <= len(QUERIES) <= 100
    assert all(query.grades.keys() <= POLICIES.keys() for query in QUERIES)
    assert all(grade in (1, 2) for query in QUERIES for grade in query.grades.values())

    async def evaluate():
        bge = BgeEmbedding(root / "bge")
        minilm = MiniLMReranker(root / "minilm")
        tokenizer = BgeTokenizer(root / "bge" / "tokenizer.json")
        try:
            vectors = await bge.embed_documents(
                [f"{h}\n\n{c}" for h, c in POLICIES.values()]
            )
            await minilm.warm_up()
            documents = []
            for (key, label), vector in zip(by_id.items(), vectors, strict=True):
                owner = ADMIN_OTHER_TENANT if label == "foreign" else EMPLOYEE_A
                edition = version(
                    document(owner, "PRIVATE" if label == "private" else "COMPANY")
                )
                documents.append(edition[0])
                insert_chunk(
                    inspector, edition, key, *POLICIES[label], vector, tokenizer
                )

            scores = {mode: [] for mode in ("vector", "keyword", "rrf", "reranked")}
            no_answer = {mode: [] for mode in scores}
            weak = {mode: [] for mode in scores}
            evidence_recall = []
            evidence_tokens = []
            evidence_no_answer = []
            async with database(pool_size=2) as uow:
                vector, keyword, current = make_branches(uow, bge)
                reranked = RetrieveKnowledge(vector, keyword, current, reranker=minilm)
                assembled = AssembleEvidence(
                    current, current, tokenizer, EvidenceLimits(5, 8)
                )
                for index, judgment in enumerate(QUERIES, 1):
                    actor = CALLERS[judgment.caller]
                    query = HybridQuery(judgment.text, document_ids=tuple(documents))
                    dense, lexical = await asyncio.gather(
                        vector.execute(query.branch_query, actor),
                        keyword.execute(query.branch_query, actor),
                    )
                    result = await reranked.execute(query, actor)
                    assert not result.warnings
                    assert result.reranked is bool(dense or lexical)
                    rankings = {
                        "vector": [by_id[row.chunk_id] for row in dense],
                        "keyword": [by_id[row.chunk_id] for row in lexical],
                        "rrf": [
                            by_id[row.evidence.chunk_id] for row in fuse(dense, lexical)
                        ],
                        "reranked": [
                            by_id[row.evidence.chunk_id] for row in result.candidates
                        ],
                    }
                    evidence = await assembled.execute(query, result, actor)
                    delivered = [by_id[item.chunk.chunk_id] for item in evidence.items]
                    forbidden = {"foreign"} | (
                        {"private"} if actor != EMPLOYEE_A else set()
                    )
                    assert all(
                        not forbidden.intersection(rows)
                        for rows in (*rankings.values(), delivered)
                    )
                    assert len(delivered) <= 8 and evidence.estimated_tokens <= 4000
                    evidence_tokens.append(evidence.estimated_tokens)
                    if judgment.grades:
                        relevant = set(judgment.grades)
                        evidence_recall.append(
                            len(relevant.intersection(delivered)) / len(relevant)
                        )
                    else:
                        evidence_no_answer.append(len(delivered))
                    for mode, rows in rankings.items():
                        assert len(rows) == len(set(rows)) <= 20
                        if judgment.grades:
                            score = metrics(rows, judgment.grades)
                            scores[mode].append(score)
                            if score["recall@5"] < 1 or score["mrr@20"] < 1:
                                weak[mode].append(
                                    (
                                        index,
                                        judgment.text,
                                        list(judgment.grades),
                                        rows[:5],
                                    )
                                )
                        else:
                            no_answer[mode].append(len(rows))
            report = {
                "dataset": "contextops-eval-v1",
                "chunks": len(POLICIES),
                "categories": dict(Counter(query.category for query in QUERIES)),
                "answerable": len(evidence_recall),
                "no_answer": len(evidence_no_answer),
                "metrics": {
                    mode: {name: mean(row[name] for row in rows) for name in rows[0]}
                    for mode, rows in scores.items()
                },
                "no_answer_candidate_counts": no_answer,
                "ranking_failures": weak,
                "evidence_recall": mean(evidence_recall),
                "evidence_peak_tokens": max(evidence_tokens),
                "no_answer_evidence_counts": evidence_no_answer,
                "unauthorized": 0,
            }
            print("RETRIEVAL_QUALITY " + json.dumps(report, sort_keys=True))
        finally:
            await bge.wait_idle()
            await minilm.wait_idle()

    asyncio.run(evaluate())
