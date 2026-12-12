import os
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

import pytest
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database
from test_database import pytestmark as database_mark
from test_document_upload_api import inspector as inspector

from contextops.modules.documents.bge_embedding import (
    BGE_MODEL,
    BgeEmbedding,
    _load_backend,
)
from contextops.modules.retrieval.application import (
    RetrievalAccessDenied,
    RetrieveVectorEvidence,
)
from contextops.modules.retrieval.domain import VectorQuery, Visibility
from contextops.modules.retrieval.postgres import PostgresVectorRepository
from contextops.shared.database import AuthorizationContext

pytestmark = [database_mark, pytest.mark.anyio]
ADMIN = AuthorizationContext(EMPLOYEE_A.tenant_id, UUID(int=0x11))
INACTIVE = AuthorizationContext(EMPLOYEE_A.tenant_id, UUID(int=0x13))
NEAREST = (1.0, 0.0) + (0.0,) * 382
ORTHOGONAL = (0.0, 1.0) + (0.0,) * 382


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def corpus(inspector):
    documents = []

    def document(owner=EMPLOYEE_A, visibility="COMPANY", *, deleted=False):
        key = uuid4()
        documents.append(key)
        inspector.execute(
            """
            INSERT INTO knowledge.documents (id, tenant_id, owner_user_id, name, visibility, deleted_at)
            VALUES (%s, %s, %s, 'Vector fixture', %s, CASE WHEN %s THEN now() END)
            """,
            (key, owner.tenant_id, owner.user_id, visibility, deleted),
        )
        return key, owner.tenant_id

    def version(
        doc, *, number=1, status="READY", active=True, revision=BGE_MODEL.revision
    ):
        key = uuid4()
        document_id, tenant = doc
        inspector.execute(
            """
            INSERT INTO knowledge.document_versions
              (id, tenant_id, document_id, version_number, original_filename, storage_key,
               content_type, file_size_bytes, checksum, status, ingestion_config,
               embedding_model, embedding_model_revision, embedding_dimensions)
            VALUES (%s, %s, %s, %s, 'fixture.pdf', %s, 'application/pdf', 100, %s, %s,
                    '{}', %s, %s, 384)
            """,
            (
                key,
                tenant,
                document_id,
                number,
                str(key),
                bytes(32),
                status,
                BGE_MODEL.name,
                revision,
            ),
        )
        if active:
            inspector.execute(
                "UPDATE knowledge.documents SET active_version_id=%s WHERE id=%s",
                (key, document_id),
            )
        return document_id, tenant, key

    def chunk(
        edition,
        vector=NEAREST,
        *,
        position=0,
        content="Synthetic evidence",
        heading="Section",
    ):
        key = uuid4()
        inspector.execute(
            """
            INSERT INTO knowledge.document_chunks
              (id, document_id, tenant_id, document_version_id, position, content,
               section_path, section_heading, page_references, token_count,
               embedding_input_token_count, content_hash, embedding)
            VALUES (%s, %s, %s, %s, %s, %s, ARRAY['Section'], %s, ARRAY[2],
                    3, 5, %s, public.array_to_vector(CAST(%s AS real[]), 384, false))
            """,
            (key, *edition, position, content, heading, bytes(32), list(vector)),
        )
        return key

    yield document, version, chunk
    with inspector.transaction():
        inspector.execute(
            "DELETE FROM knowledge.document_chunks WHERE document_id=ANY(%s)",
            (documents,),
        )
        inspector.execute(
            "UPDATE knowledge.documents SET active_version_id=NULL WHERE id=ANY(%s)",
            (documents,),
        )
        inspector.execute(
            "DELETE FROM knowledge.document_versions WHERE document_id=ANY(%s)",
            (documents,),
        )
        inspector.execute(
            "DELETE FROM knowledge.documents WHERE id=ANY(%s)", (documents,)
        )


async def test_exact_rank_stable_ties_and_metadata(corpus):
    document, version, chunk = corpus
    company = document()
    active = version(company)
    lower = chunk(active, ORTHOGONAL)
    ties = sorted(chunk(active, position=position) for position in range(1, 24))
    async with database() as uow:
        repo = PostgresVectorRepository(uow)
        query = VectorQuery("fixture", document_ids=(company[0],))
        rows = await repo.search(query, EMPLOYEE_B, NEAREST, BGE_MODEL)
        assert [row.chunk_id for row in rows] == ties[:20]
        assert [row.rank for row in rows] == list(range(1, 21))
        assert all(row.cosine_similarity == pytest.approx(1) for row in rows)
        first = rows[0]
        assert (first.document_id, first.version_id) == (company[0], active[2])
        assert (first.section_heading, first.section_path, first.page_references) == (
            "Section",
            ("Section",),
            (2,),
        )
        rows = await repo.search(query, EMPLOYEE_B, ORTHOGONAL, BGE_MODEL)
        assert rows[0].chunk_id == lower and rows[1].cosine_similarity == pytest.approx(
            0
        )


async def test_authorization_and_version_checks_precede_limit(corpus):
    document, version, chunk = corpus
    company = document()
    ready = version(company)
    allowed = chunk(ready, ORTHOGONAL)
    chunk(version(company, number=2, status="FAILED", active=False))
    chunk(version(company, number=3, status="SUPERSEDED", active=False))
    chunk(version(company, number=4, status="PROCESSING", active=False))
    private = document(visibility="PRIVATE")
    private_chunk = chunk(version(private))
    foreign = document(ADMIN_OTHER_TENANT)
    chunk(version(foreign))
    deleted = document(deleted=True)
    chunk(version(deleted))
    pending = document()
    chunk(version(pending, status="PENDING"))
    incompatible = document()
    chunk(version(incompatible, revision="old-model-revision"))
    ids = tuple(
        item[0] for item in (company, private, foreign, deleted, pending, incompatible)
    )
    async with database() as uow:
        repo = PostgresVectorRepository(uow)
        for caller in (EMPLOYEE_B, ADMIN):
            rows = await repo.search(
                VectorQuery("fixture", document_ids=ids, limit=1),
                caller,
                NEAREST,
                BGE_MODEL,
            )
            assert [row.chunk_id for row in rows] == [allowed]
            assert (
                await repo.search(
                    VectorQuery("fixture", Visibility.PRIVATE, ids),
                    caller,
                    NEAREST,
                    BGE_MODEL,
                )
                == ()
            )
        rows = await repo.search(
            VectorQuery("fixture", Visibility.PRIVATE, ids),
            EMPLOYEE_A,
            NEAREST,
            BGE_MODEL,
        )
        assert [row.chunk_id for row in rows] == [private_chunk]
        assert (
            await repo.search(
                VectorQuery("fixture", Visibility.COMPANY, (private[0],)),
                EMPLOYEE_A,
                NEAREST,
                BGE_MODEL,
            )
            == ()
        )
        for caller in (INACTIVE, AuthorizationContext(EMPLOYEE_A.tenant_id, uuid4())):
            with pytest.raises(RetrievalAccessDenied):
                await repo.search(VectorQuery("fixture"), caller, NEAREST, BGE_MODEL)


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_RETRIEVAL_MODEL_DIR"),
    reason="requires pinned local BGE files",
)
async def test_offline_bge_and_pgvector(corpus):
    document, version, chunk = corpus
    load_times = []

    def timed_load(path, threads):
        start = perf_counter()
        backend = _load_backend(path, threads)
        load_times.append(perf_counter() - start)
        return backend

    model = BgeEmbedding(
        Path(os.environ["CONTEXTOPS_RETRIEVAL_MODEL_DIR"]), loader=timed_load
    )
    relevant = "The warehouse forklift inspection includes checking brakes, tires and forks before each shift."
    unrelated = "Astronomers track distant planets by measuring changes in the brightness of stars."
    query = VectorQuery("What should I inspect before operating a warehouse forklift?")
    start = perf_counter()
    await model.embed_query(query.text)
    cold = perf_counter() - start
    relevant_vector, unrelated_vector = await model.embed_documents(
        [relevant, unrelated]
    )
    first, second = document(), document()
    expected = chunk(version(first), relevant_vector, content=relevant)
    other = chunk(version(second), unrelated_vector, content=unrelated)
    query = VectorQuery(query.text, document_ids=(first[0], second[0]))
    start = perf_counter()
    vector = await model.embed_query(query.text)
    warm = perf_counter() - start
    async with database() as uow:
        repo = PostgresVectorRepository(uow)
        async with uow.authenticated(EMPLOYEE_B):
            pass  # Warm the pool before timing the authorized SQL path.
        start = perf_counter()
        results = await repo.search(query, EMPLOYEE_B, vector, model.identity)
        sql = perf_counter() - start
        assert (
            await RetrieveVectorEvidence(model, repo).execute(query, EMPLOYEE_B)
            == results
        )
    assert [row.chunk_id for row in results] == [expected, other]
    assert results[0].cosine_similarity > results[1].cosine_similarity
    (load,) = load_times
    print(
        f"Retrieval smoke: model load {load:.3f}s; first query total {cold:.3f}s; "
        f"warm query {warm:.3f}s; scoped SQL {sql:.3f}s"
    )
