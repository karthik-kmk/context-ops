from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database
from test_database import pytestmark as database_mark
from test_vector_retrieval_pg import ADMIN, INACTIVE
from test_vector_retrieval_pg import anyio_backend as anyio_backend
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.retrieval.application import (
    RetrievalAccessDenied,
    RetrieveKeywordEvidence,
)
from contextops.modules.retrieval.domain import KeywordQuery, Visibility
from contextops.modules.retrieval.postgres import (
    _KEYWORD_SEARCH,
    PostgresKeywordRepository,
    _scope_params,
)
from contextops.shared.database import AuthorizationContext

pytestmark = [database_mark, pytest.mark.anyio]


async def test_keyword_phrase_stemming_heading_weight_and_stable_ties(corpus):
    document, version, chunk = corpus
    company = document()
    edition = version(company, revision="other-model-revision")
    heading = chunk(edition, heading="Forklift inspections")
    ties = sorted(
        chunk(edition, position=position, content="Forklift inspections.")
        for position in range(1, 24)
    )
    other = document()
    separated = chunk(version(other), content="Forklift safety inspections.")
    async with database() as uow:
        use_case = RetrieveKeywordEvidence(PostgresKeywordRepository(uow))
        phrase = KeywordQuery('"forklift inspection"', document_ids=(company[0],))
        rows = await use_case.execute(phrase, EMPLOYEE_B)
        assert [row.chunk_id for row in rows] == [heading, *ties[:19]]
        assert [row.rank for row in rows] == list(range(1, 21))
        assert rows[0].keyword_score > rows[1].keyword_score > 0
        assert (rows[0].document_id, rows[0].version_id, rows[0].section_heading) == (
            company[0],
            edition[2],
            "Forklift inspections",
        )
        words = KeywordQuery("forklift inspection", document_ids=(other[0],))
        rows = await use_case.execute(words, EMPLOYEE_B)
        assert [row.chunk_id for row in rows] == [separated]
        assert (
            await use_case.execute(
                KeywordQuery('"forklift inspection"', document_ids=(other[0],)),
                EMPLOYEE_B,
            )
            == ()
        )


async def test_keyword_empty_parsing_and_parameter_binding(corpus):
    document, version, chunk = corpus
    company = document()
    evidence = chunk(version(company), content="Warehouse ventilation")
    async with database() as uow:
        search = RetrieveKeywordEvidence(PostgresKeywordRepository(uow))
        for value in ("the and or", "... !!! ---", "ware", "'; SELECT 1; --"):
            assert await search.execute(KeywordQuery(value), EMPLOYEE_B) == ()
        rows = await search.execute(KeywordQuery("ventilation"), EMPLOYEE_B)
        assert [row.chunk_id for row in rows] == [evidence]


async def test_keyword_authorization_and_active_version_filter_precede_limit(
    corpus, inspector
):
    document, version, chunk = corpus
    company = document()
    allowed = chunk(version(company), content="Forklift")
    chunk(version(company, number=2, status="FAILED", active=False), heading="Forklift")
    chunk(
        version(company, number=3, status="SUPERSEDED", active=False),
        heading="Forklift",
    )
    staged = version(company, number=4, status="PROCESSING", active=False)
    chunk(staged, heading="Forklift")
    private = document(visibility="PRIVATE")
    owned = chunk(version(private), heading="Forklift")
    foreign = document(ADMIN_OTHER_TENANT)
    chunk(version(foreign), heading="Forklift")
    deleted = document(deleted=True)
    chunk(version(deleted), heading="Forklift")
    pending = document()
    chunk(version(pending, status="PENDING", active=False), heading="Forklift")
    ids = tuple(item[0] for item in (company, private, foreign, deleted, pending))
    async with database() as uow:
        repo = PostgresKeywordRepository(uow)
        for caller in (EMPLOYEE_B, ADMIN):
            rows = await repo.search(
                KeywordQuery("forklift", document_ids=ids, limit=1), caller
            )
            assert [row.chunk_id for row in rows] == [allowed]
            assert (
                await repo.search(
                    KeywordQuery("forklift", Visibility.PRIVATE, ids), caller
                )
                == ()
            )
        rows = await repo.search(
            KeywordQuery("forklift", Visibility.PRIVATE, ids), EMPLOYEE_A
        )
        assert [row.chunk_id for row in rows] == [owned]
        assert (
            await repo.search(
                KeywordQuery("forklift", Visibility.COMPANY, (private[0],)), EMPLOYEE_A
            )
            == ()
        )
        for caller in (INACTIVE, AuthorizationContext(EMPLOYEE_A.tenant_id, uuid4())):
            with pytest.raises(RetrievalAccessDenied):
                await repo.search(KeywordQuery("forklift"), caller)
        inspector.execute(
            "UPDATE knowledge.document_versions SET status='PENDING' WHERE id=%s",
            (staged[2],),
        )
        rows = await repo.search(
            KeywordQuery("forklift", document_ids=(company[0],)), EMPLOYEE_B
        )
        assert [row.chunk_id for row in rows] == [allowed]


async def test_keyword_gin_and_restricted_query_plan(corpus, inspector):
    document, version, _ = corpus
    document_count, chunks_per_document = 25, 200
    insert_chunks = """
        INSERT INTO knowledge.document_chunks
          (document_id, tenant_id, document_version_id, position, content, section_path,
           section_heading, page_references, token_count, embedding_input_token_count, content_hash, embedding)
        SELECT %s, %s, %s, n,
               CASE WHEN n = 1 AND %s THEN 'zircon bearing' ELSE 'warehouse inventory' END,
               ARRAY[]::text[], '', ARRAY[1], 2, 4, %s,
               public.array_to_vector(ARRAY[1.0::real] || array_fill(0.0::real, ARRAY[383]), 384, false)
        FROM generate_series(1, %s) AS n
        """
    for offset in range(document_count):
        edition = version(document())
        inspector.execute(
            insert_chunks, (*edition, offset < 5, bytes(32), chunks_per_document)
        )
    inspector.execute("ANALYZE knowledge.document_chunks")
    query = KeywordQuery("zircon")
    async with database() as uow:
        async with uow.authenticated(EMPLOYEE_B) as session:
            assert await session.scalar(text("SELECT current_user")) == "contextops_app"
            definition = await session.scalar(
                text("""
                SELECT indexdef FROM pg_catalog.pg_indexes
                WHERE schemaname='knowledge'
                  AND indexname='idx_document_chunks_search_vector'
            """)
            )
            assert "USING gin (search_vector)" in definition
            plan = await session.scalar(
                text("EXPLAIN (ANALYZE, FORMAT JSON) " + _KEYWORD_SEARCH.text),
                {**_scope_params(query, EMPLOYEE_B), "keyword": query.text},
            )
        start = perf_counter()
        rows = await PostgresKeywordRepository(uow).search(query, EMPLOYEE_B)
        scoped_ms = (perf_counter() - start) * 1000
    statement = plan[0]
    assert len(rows) == statement["Plan"]["Actual Rows"] == 5

    def access_paths(node):
        if "Relation Name" in node or "Index Name" in node:
            yield f"{node['Node Type']} on {node.get('Index Name', node.get('Relation Name'))}"
        for child in node.get("Plans", ()):
            yield from access_paths(child)

    paths = ", ".join(access_paths(statement["Plan"]))
    print(
        f"Keyword fixture: {document_count * chunks_per_document} chunks across "
        f"{document_count} documents; scoped call {scoped_ms:.2f} ms; "
        f"EXPLAIN execution {statement['Execution Time']:.2f} ms; {paths}"
    )
