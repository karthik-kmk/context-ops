import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from unittest.mock import AsyncMock, Mock

import pytest
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database
from test_database import pytestmark as database_mark
from test_vector_retrieval_pg import ADMIN, NEAREST, ORTHOGONAL
from test_vector_retrieval_pg import anyio_backend as anyio_backend
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.documents.bge_embedding import BGE_MODEL, BgeEmbedding
from contextops.modules.retrieval.application import (
    RetrievalAccessDenied,
    RetrieveKeywordEvidence,
    RetrieveVectorEvidence,
)
from contextops.modules.retrieval.domain import (
    HybridQuery,
    RetrievalMode,
    RetrievalWarning,
    Visibility,
)
from contextops.modules.retrieval.hybrid import RetrieveKnowledge
from contextops.modules.retrieval.postgres import (
    PostgresEvidenceRevalidator,
    PostgresKeywordRepository,
    PostgresVectorRepository,
)
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode

pytestmark = [database_mark, pytest.mark.anyio]


def make_branches(uow, embedder=None):
    if embedder is None:
        embedder = Mock(identity=BGE_MODEL, embed_query=AsyncMock(return_value=NEAREST))
    return (
        RetrieveVectorEvidence(embedder, PostgresVectorRepository(uow)),
        RetrieveKeywordEvidence(PostgresKeywordRepository(uow)),
        PostgresEvidenceRevalidator(uow),
    )


async def test_hybrid_authorization_and_failed_reindex(corpus):
    document, version, chunk = corpus
    company = document()
    shared = chunk(version(company), ORTHOGONAL, content="Forklift")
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
    owned = chunk(version(private), heading="Forklift")
    hidden = (document(ADMIN_OTHER_TENANT), document(deleted=True))
    for item in hidden:
        chunk(version(item), heading="Forklift")
    ids = tuple(item[0] for item in (company, private, *hidden))
    async with database(pool_size=2) as uow:
        vector, keyword, current = make_branches(uow)
        search = RetrieveKnowledge(vector, keyword, current)
        for caller in (EMPLOYEE_B, ADMIN):
            query = HybridQuery("forklift", document_ids=ids, limit=1)
            for branch in (vector, keyword):
                rows = await branch.execute(query.branch_query, caller)
                assert [row.chunk_id for row in rows] == [shared]
            result = await search.execute(query, caller)
            assert [row.evidence.chunk_id for row in result.candidates] == [shared]
            assert result.candidates[0].rrf_score == 2 / 61
        query = HybridQuery("forklift", Visibility.PRIVATE, ids)
        result = await search.execute(query, EMPLOYEE_A)
        assert [row.evidence.chunk_id for row in result.candidates] == [owned]
        assert (await search.execute(query, ADMIN)).candidates == ()


async def test_independent_sessions_and_no_vector_transaction_during_inference(corpus):
    document, version, chunk = corpus
    chunk(version(document()), content="Forklift")
    sessions = []
    keyword_open, vector_open = asyncio.Event(), asyncio.Event()
    async with database(pool_size=2) as uow:

        @asynccontextmanager
        async def observe(context):
            async with uow.authenticated(context) as session:
                sessions.append(session)
                if len(sessions) == 1:
                    keyword_open.set()
                    await vector_open.wait()
                elif len(sessions) == 2:
                    vector_open.set()
                yield session

        async def embed(_):
            await keyword_open.wait()
            assert len(sessions) == 1
            return NEAREST

        observed = Mock(authenticated=observe)
        branches = make_branches(observed, Mock(identity=BGE_MODEL, embed_query=embed))
        async with asyncio.timeout(5):
            result = await RetrieveKnowledge(*branches).execute(
                HybridQuery("forklift"), EMPLOYEE_B
            )
    assert result.mode is RetrievalMode.HYBRID
    assert len(sessions) == len({id(session) for session in sessions}) == 3
    assert all(not session.in_transaction() for session in sessions)


@pytest.mark.parametrize("change", ["activation", "deletion", "revocation"])
async def test_revalidation_rejects_stale_or_revoked_evidence(
    change, corpus, inspector
):
    document, version, chunk = corpus
    company = document()
    old = version(company)
    stale = chunk(old, content="Forklift old material")
    new = version(company, number=2, status="PROCESSING", active=False)
    active = chunk(new, content="Forklift current material")
    vector_finished = asyncio.Event()
    async with database(pool_size=2) as uow:
        vector, keyword, current = make_branches(uow)

        async def read_vector(query, context):
            rows = await vector.execute(query, context)
            assert [row.chunk_id for row in rows] == [stale]
            vector_finished.set()
            return rows

        async def read_keyword(query, context):
            await vector_finished.wait()
            if change == "activation":
                with inspector.transaction():
                    inspector.execute(
                        "UPDATE knowledge.document_versions SET status='READY' WHERE id=%s",
                        (new[2],),
                    )
                    inspector.execute(
                        "UPDATE knowledge.document_versions SET status='SUPERSEDED' WHERE id=%s",
                        (old[2],),
                    )
                    inspector.execute(
                        "UPDATE knowledge.documents SET active_version_id=%s WHERE id=%s",
                        (new[2], company[0]),
                    )
            return await keyword.execute(query, context)

        async def revalidate(query, context, ids):
            if change == "deletion":
                inspector.execute(
                    "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s",
                    (company[0],),
                )
            elif change == "revocation":
                inspector.execute(
                    "UPDATE identity.users SET status='INACTIVE' WHERE id=%s",
                    (EMPLOYEE_B.user_id,),
                )
            return await current.current(query, context, ids)

        search = RetrieveKnowledge(
            Mock(execute=read_vector),
            Mock(execute=read_keyword),
            Mock(current=revalidate),
        )
        query = HybridQuery("forklift", document_ids=(company[0],))
        if change == "revocation":
            try:
                with pytest.raises(RetrievalAccessDenied):
                    await search.execute(query, EMPLOYEE_B)
            finally:
                inspector.execute(
                    "UPDATE identity.users SET status='ACTIVE' WHERE id=%s",
                    (EMPLOYEE_B.user_id,),
                )
        else:
            result = await search.execute(query, EMPLOYEE_B)
            expected = [active] if change == "activation" else []
            assert [row.evidence.chunk_id for row in result.candidates] == expected
            if expected:
                assert result.candidates[0].vector is None


async def test_real_keyword_fallback_with_unavailable_model(corpus):
    document, version, chunk = corpus
    company = document()
    expected = chunk(version(company), content="Forklift")
    missing = Mock(
        identity=BGE_MODEL,
        embed_query=AsyncMock(
            side_effect=EmbeddingError(EmbeddingErrorCode.MODEL_UNAVAILABLE)
        ),
    )
    async with database(pool_size=2) as uow:
        result = await RetrieveKnowledge(*make_branches(uow, missing)).execute(
            HybridQuery("forklift", document_ids=(company[0],)), EMPLOYEE_B
        )
    assert result.mode is RetrievalMode.KEYWORD_ONLY
    assert result.warnings == (RetrievalWarning.VECTOR_UNAVAILABLE,)
    assert [item.evidence.chunk_id for item in result.candidates] == [expected]


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_HYBRID_MODEL_DIR"),
    reason="requires approved offline BGE files",
)
async def test_real_offline_hybrid(corpus):
    document, version, chunk = corpus
    model = BgeEmbedding(Path(os.environ["CONTEXTOPS_HYBRID_MODEL_DIR"]))
    query_text = "forklift inspection"
    await model.embed_query(query_text)
    passages = (
        "Forklift inspections check brakes, tires, and forks before use.",
        "Astronomers track distant planets.",
    )
    embeddings = await model.embed_documents(passages)
    documents = [document(), document()]
    expected, unrelated = [
        chunk(version(doc), embedding, content=passage)
        for doc, embedding, passage in zip(documents, embeddings, passages, strict=True)
    ]
    timings = {}

    def measured(name, branch):
        async def execute(query, context):
            start = perf_counter()
            result = await branch.execute(query, context)
            timings[name] = (perf_counter() - start) * 1000
            return result

        return Mock(execute=execute)

    async with database(pool_size=2) as uow:
        vector, keyword, current = make_branches(uow, model)

        async def warm_connection():
            async with uow.authenticated(EMPLOYEE_B):
                await asyncio.sleep(0)

        await asyncio.gather(warm_connection(), warm_connection())
        use_case = RetrieveKnowledge(
            measured("vector", vector), measured("keyword", keyword), current
        )
        start = perf_counter()
        result = await use_case.execute(
            HybridQuery(query_text, document_ids=tuple(doc[0] for doc in documents)),
            EMPLOYEE_B,
        )
        total = (perf_counter() - start) * 1000
    assert result.mode is RetrievalMode.HYBRID
    assert [row.evidence.chunk_id for row in result.candidates] == [expected, unrelated]
    ranks = [
        (row.vector.rank, row.keyword.rank if row.keyword else None)
        for row in result.candidates
    ]
    assert ranks == [(1, 1), (2, None)]
    assert result.candidates[0].rrf_score == 2 / 61
    print(
        f"Hybrid smoke: two chunks, forklift then astronomy, (vector, keyword) ranks {ranks}; "
        f"warm vector {timings['vector']:.2f} ms, keyword {timings['keyword']:.2f} ms, total {total:.2f} ms"
    )
