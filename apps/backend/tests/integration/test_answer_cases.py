from collections import Counter

from answer_cases import EXTRA, cases
from retrieval_corpus_v1 import POLICIES, QUERIES


def test_frozen_judgments():
    rows = cases()
    assert len(QUERIES) == 52
    assert [(r.question, r.caller) for r in rows[:52]] == [
        (q.text, q.caller) for q in QUERIES
    ]
    assert Counter(r.status for r in rows) == {
        "ANSWERED": 47,
        "PARTIAL": 2,
        "INSUFFICIENT_EVIDENCE": 6,
    }
    for row in rows:
        assert row.facts and set(row.sources) <= set(row.scope) <= set(POLICIES) | set(
            EXTRA
        )
        assert "foreign" not in row.sources
        if row.caller != "employee":
            assert "private" not in row.sources
