import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database
from test_database import pytestmark as database_mark
from test_hybrid_retrieval_pg import make_branches
from test_vector_retrieval_pg import ORTHOGONAL
from test_vector_retrieval_pg import anyio_backend as anyio_backend
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.retrieval.application import RetrievalAccessDenied
from contextops.modules.retrieval.domain import (
    HybridQuery,
    RetrievalMode,
    RetrievalWarning,
)
from contextops.modules.retrieval.hybrid import RetrieveKnowledge
from contextops.modules.retrieval.minilm import MiniLMReranker
from contextops.modules.retrieval.reranking import RerankerUnavailable, RerankPassage

pytestmark = [database_mark, pytest.mark.anyio]


@pytest.mark.parametrize("change", ["activation", "delete", "revoke", "fallback"])
async def test_authorized_reranking_revalidates_after_inference_or_fallback(
    change, corpus, inspector
):
    document, version, chunk = corpus
    company = document()
    active = version(company)
    chunk(active, heading="Section", content="Forklift old brakes")
    staged = version(company, number=2, status="PROCESSING", active=False)
    chunk(staged, content="Forklift revised brakes")
    chunk(
        version(company, number=3, status="SUPERSEDED", active=False),
        content="Forklift superseded",
    )
    for doc in (
        document(EMPLOYEE_A, visibility="PRIVATE"),
        document(ADMIN_OTHER_TENANT),
        document(deleted=True),
    ):
        chunk(version(doc), content="Forklift hidden")
    other = document()
    surviving = chunk(version(other), content="Forklift tires")

    async def score(query, passages):
        assert query == "forklift"
        assert set(passages) == {
            RerankPassage("Section", "Forklift old brakes"),
            RerankPassage("Section", "Forklift tires"),
        }
        assert inspector.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE usename='contextops_app' AND state='idle in transaction'"
        ).fetchone() == (0,)
        if change == "activation":
            with inspector.transaction():
                inspector.execute(
                    "UPDATE knowledge.document_versions SET status='SUPERSEDED' WHERE id=%s",
                    (active[2],),
                )
                inspector.execute(
                    "UPDATE knowledge.document_versions SET status='READY' WHERE id=%s",
                    (staged[2],),
                )
                inspector.execute(
                    "UPDATE knowledge.documents SET active_version_id=%s WHERE id=%s",
                    (staged[2], company[0]),
                )
        elif change == "revoke":
            inspector.execute(
                "UPDATE identity.users SET status='INACTIVE' WHERE id=%s",
                (EMPLOYEE_B.user_id,),
            )
        else:
            inspector.execute(
                "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s",
                (company[0],),
            )
        if change == "fallback":
            raise RerankerUnavailable
        return tuple(4.0 if "old" in item.content else 1.0 for item in passages)

    reranker = Mock(score=AsyncMock(side_effect=score))
    async with database(pool_size=2) as uow:
        use_case = RetrieveKnowledge(*make_branches(uow), reranker=reranker)
        if change == "revoke":
            try:
                with pytest.raises(RetrievalAccessDenied):
                    await use_case.execute(HybridQuery("forklift"), EMPLOYEE_B)
            finally:
                inspector.execute(
                    "UPDATE identity.users SET status='ACTIVE' WHERE id=%s",
                    (EMPLOYEE_B.user_id,),
                )
        else:
            result = await use_case.execute(HybridQuery("forklift"), EMPLOYEE_B)
            assert result.mode is RetrievalMode.HYBRID
            assert [item.evidence.chunk_id for item in result.candidates] == [surviving]
            assert result.candidates[0].rank == 1
            assert result.reranked is (change != "fallback")
            assert result.warnings == (
                (RetrievalWarning.RERANKER_UNAVAILABLE,) if change == "fallback" else ()
            )
    reranker.score.assert_awaited_once()


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_MINILM_DIR"),
    reason="requires approved pinned MiniLM artifacts",
)
async def test_labeled_rrf_and_local_rerank_comparison(corpus):
    document, version, chunk = corpus
    relevant_doc, unrelated_doc = document(), document()
    relevant = chunk(
        version(relevant_doc),
        ORTHOGONAL,
        heading="Warehouse safety",
        content="Inspect the forklift before each shift. Examine the brakes, tires, and forks.",
    )
    unrelated = chunk(
        version(unrelated_doc),
        heading="Astronomy",
        content="Astronomers track distant planets.",
    )
    labels = {relevant: "forklift (relevant)", unrelated: "astronomy (unrelated)"}
    model = MiniLMReranker(Path(os.environ["CONTEXTOPS_MINILM_DIR"]))
    await model.warm_up()
    query = HybridQuery(
        "How do I check the forklift before operating it?",
        document_ids=(relevant_doc[0], unrelated_doc[0]),
    )
    async with database(pool_size=2) as uow:
        branches = make_branches(uow)
        rrf = await RetrieveKnowledge(*branches).execute(query, EMPLOYEE_B)
        reranked = await RetrieveKnowledge(*branches, reranker=model).execute(
            query, EMPLOYEE_B
        )
    assert reranked.reranked
    original = {item.evidence.chunk_id: item for item in rrf.candidates}
    assert set(original) == {item.evidence.chunk_id for item in reranked.candidates}
    for item in reranked.candidates:
        old = original[item.evidence.chunk_id]
        assert (item.rrf_rank, item.rrf_score, item.vector, item.keyword) == (
            old.rank,
            old.rrf_score,
            old.vector,
            old.keyword,
        )
    print(
        "Labeled RRF order:",
        [labels[item.evidence.chunk_id] for item in rrf.candidates],
        "MiniLM order:",
        [labels[item.evidence.chunk_id] for item in reranked.candidates],
    )
