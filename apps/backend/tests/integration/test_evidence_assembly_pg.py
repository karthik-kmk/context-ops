import os
from pathlib import Path
from time import perf_counter
from unittest.mock import AsyncMock, Mock

import pytest
from test_database import ADMIN_OTHER_TENANT, EMPLOYEE_A, EMPLOYEE_B, database
from test_database import pytestmark as database_mark
from test_vector_retrieval_pg import anyio_backend as anyio_backend
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.documents.bge_tokenizer import BgeTokenizer
from contextops.modules.retrieval.application import RetrievalAccessDenied
from contextops.modules.retrieval.domain import (
    HybridCandidate,
    HybridQuery,
    HybridResult,
    RetrievalMode,
    Visibility,
)
from contextops.modules.retrieval.evidence import AssembleEvidence, EvidenceKind
from contextops.modules.retrieval.postgres import PostgresEvidenceRevalidator

pytestmark = [database_mark, pytest.mark.anyio]


class Characters:
    def count(self, text, *, special_tokens=False):
        return len(text) + (2 if special_tokens else 0)


def ranked(*chunks):
    return HybridResult(
        tuple(
            HybridCandidate(row, rank, 1 / (60 + rank), None, None, rank)
            for rank, row in enumerate(chunks, 1)
        ),
        RetrievalMode.HYBRID,
        (),
    )


async def test_neighbor_batch_applies_filters_and_stays_in_authorized_ready_versions(
    corpus,
):
    document, version, chunk = corpus
    doc = document()
    active = version(doc)
    left = chunk(active, position=0)
    anchor = chunk(active, position=1)
    right = chunk(active, position=2)
    chunk(active, position=3)
    failed = version(doc, number=2, status="FAILED", active=False)
    superseded = version(doc, number=3, status="SUPERSEDED", active=False)
    staged = version(doc, number=4, status="PROCESSING", active=False)
    excluded_anchors = []
    for edition in (failed, superseded, staged):
        excluded_anchors.append(chunk(edition, position=1))
        chunk(edition, position=2)
    private_doc = document(EMPLOYEE_A, visibility="PRIVATE")
    private_version = version(private_doc)
    private = chunk(private_version, position=1)
    private_neighbor = chunk(private_version, position=2)
    for hidden in (document(ADMIN_OTHER_TENANT), document(deleted=True)):
        edition = version(hidden)
        excluded_anchors.append(chunk(edition, position=1))
        chunk(edition, position=2)
    second_doc = document()
    edition = version(second_doc)
    second_anchor = chunk(edition, position=1)
    second_neighbor = chunk(edition, position=2)
    async with database() as uow:
        repo = PostgresEvidenceRevalidator(uow)
        full = HybridQuery("fixture")
        rows = await repo.neighbors(
            full.branch_query, EMPLOYEE_B, (anchor, private, *excluded_anchors)
        )
        assert {item.chunk.chunk_id for item in rows} == {left, right}
        query = HybridQuery("fixture", Visibility.PRIVATE, (private_doc[0], doc[0]))
        rows = await repo.neighbors(query.branch_query, EMPLOYEE_A, (private, anchor))
        assert [item.chunk.chunk_id for item in rows] == [private_neighbor]
        assert (
            await repo.neighbors(query.branch_query, EMPLOYEE_B, (private, anchor))
            == ()
        )
        limited = HybridQuery("fixture", document_ids=(second_doc[0],))
        assert await repo.neighbors(limited.branch_query, EMPLOYEE_B, (anchor,)) == ()
        evidence = await repo.current(
            full.branch_query, EMPLOYEE_B, (anchor, second_anchor)
        )
        neighbor_spy = Mock(neighbors=AsyncMock(wraps=repo.neighbors))
        current_spy = Mock(current=AsyncMock(wraps=repo.current))
        result = await AssembleEvidence(
            neighbor_spy, current_spy, Characters()
        ).execute(full, ranked(evidence[anchor], evidence[second_anchor]), EMPLOYEE_B)
        neighbor_spy.neighbors.assert_awaited_once_with(
            full.branch_query, EMPLOYEE_B, (anchor, second_anchor)
        )
        current_spy.current.assert_awaited_once()
        assert [item.chunk.chunk_id for item in result.items] == [
            anchor,
            second_anchor,
            left,
            right,
            second_neighbor,
        ]
        assert [item.kind for item in result.items] == [EvidenceKind.ANCHOR] * 2 + [
            EvidenceKind.NEIGHBOR
        ] * 3


@pytest.mark.parametrize("change", ["activation", "delete", "revoke"])
async def test_revalidation_after_expansion_drops_stale_evidence(
    change, corpus, inspector
):
    document, version, chunk = corpus
    doc = document()
    original = version(doc)
    anchor = chunk(original, position=1)
    old_neighbor = chunk(original, position=2)
    pending = version(doc, number=2, status="PROCESSING", active=False)
    chunk(pending, position=2)
    query = HybridQuery("fixture", document_ids=(doc[0],))
    async with database() as uow:
        repo = PostgresEvidenceRevalidator(uow)
        before = await repo.current(query.branch_query, EMPLOYEE_B, (anchor,))

        async def mutate_before_revalidation(branch_query, caller, ids):
            assert ids == (anchor, old_neighbor)
            if change == "activation":
                with inspector.transaction():
                    inspector.execute(
                        "UPDATE knowledge.document_versions SET status='SUPERSEDED' WHERE id=%s",
                        (original[2],),
                    )
                    inspector.execute(
                        "UPDATE knowledge.document_versions SET status='READY' WHERE id=%s",
                        (pending[2],),
                    )
                    inspector.execute(
                        "UPDATE knowledge.documents SET active_version_id=%s WHERE id=%s",
                        (pending[2], doc[0]),
                    )
            elif change == "delete":
                inspector.execute(
                    "UPDATE knowledge.documents SET deleted_at=now() WHERE id=%s",
                    (doc[0],),
                )
            else:
                inspector.execute(
                    "UPDATE identity.users SET status='INACTIVE' WHERE id=%s",
                    (EMPLOYEE_B.user_id,),
                )
            return await repo.current(branch_query, caller, ids)

        assembly = AssembleEvidence(
            repo, Mock(current=mutate_before_revalidation), Characters()
        )
        if change == "revoke":
            try:
                with pytest.raises(RetrievalAccessDenied):
                    await assembly.execute(query, ranked(before[anchor]), EMPLOYEE_B)
            finally:
                inspector.execute(
                    "UPDATE identity.users SET status='ACTIVE' WHERE id=%s",
                    (EMPLOYEE_B.user_id,),
                )
        else:
            result = await assembly.execute(query, ranked(before[anchor]), EMPLOYEE_B)
            assert (result.items, result.serialized, result.estimated_tokens) == (
                (),
                "",
                0,
            )


@pytest.mark.skipif(
    not os.getenv("CONTEXTOPS_EVIDENCE_TOKENIZER"),
    reason="requires approved BGE tokenizer",
)
async def test_assembly_bge_token_budget_and_latency(corpus):
    document, version, chunk = corpus
    tokenizer = BgeTokenizer(Path(os.environ["CONTEXTOPS_EVIDENCE_TOKENIZER"]))
    tokenizer.count("Warm the tokenizer")
    docs = [document() for _ in range(8)]
    anchors = []
    body = "Before operating a forklift, inspect brakes, steering, and tires. Record defects before use. "
    for index, doc in enumerate(docs, 1):
        edition = version(doc)
        for position in range(3):
            item = chunk(
                edition,
                position=position,
                heading=f"Safety section {index}",
                content=f"Document {index}, position {position}. " + body * 9,
            )
            if position == 1:
                anchors.append(item)
    query = HybridQuery("forklift", document_ids=tuple(doc[0] for doc in docs))
    async with database() as uow:
        repo = PostgresEvidenceRevalidator(uow)
        evidence = await repo.current(query.branch_query, EMPLOYEE_B, tuple(anchors))
        ranking = ranked(*(evidence[value] for value in anchors))
        use_case = AssembleEvidence(repo, repo, tokenizer)
        start = perf_counter()
        result = await use_case.execute(query, ranking, EMPLOYEE_B)
        elapsed = (perf_counter() - start) * 1000
    assert len(result.items) == 8
    assert sum(item.kind is EvidenceKind.ANCHOR for item in result.items) == 5
    assert (
        result.estimated_tokens
        == tokenizer.count(result.serialized, special_tokens=True)
        <= 4000
    )
    print(
        f"Evidence fixture: 24 chunks in 8 documents, 8 ranked candidates, "
        f"{len(result.items)} returned, {result.estimated_tokens} BGE tokens, assembly {elapsed:.2f} ms"
    )
