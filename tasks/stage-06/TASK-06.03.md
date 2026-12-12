# TASK-06.03 — Hybrid search and Reciprocal Rank Fusion

## Objective
Combine the existing authorized vector and keyword retrieval branches into a typed internal hybrid retrieval use case. Follow AGENTS.md and canonical HLD/LLD/API contracts. Inspect existing implementation before changing it.

## Implementation
- Reuse TASK-06.01 and TASK-06.02 ports/use cases, shared authorization predicates and caller context. Validate input once consistently; preserve visibility/document filters in both branches.
- Run both branches concurrently with independent caller-scoped database sessions/transactions; never share an AsyncSession across concurrent tasks. Embedding inference stays outside transactions.
- Retrieve up to 20 candidates per branch. Implement pure RRF with k=60, one-based ranks, absent branch contribution zero. Deduplicate by chunk ID, never count a duplicate twice within a branch. Sort descending fused score then chunk ID for deterministic ties. Return at most 20 fused candidates. Preserve typed original scores/ranks and evidence metadata; do not interpret scores as confidence.
- Return typed actual retrieval mode HYBRID, VECTOR_ONLY or KEYWORD_ONLY and safe warnings. A successful empty branch is not a failed branch. If one branch has a classified transient availability failure or timeout, return the successful branch; if both fail, return a typed unavailable error, not empty evidence. Invalid input and authorization/security failures must fail closed, not degrade. Unexpected programming/integrity errors must not be silently swallowed. Explicit cancellation propagates; cancel and await sibling tasks and release sessions on failure/cancellation. Use bounded configurable branch/overall deadlines consistent with existing settings; document defaults. Native inference may finish after caller cancellation but must retain its bounded slot until completion.
- Handle active-version changes between branch snapshots: revalidate merged candidate identities and current authorization/active READY status in a short caller-scoped transaction before returning evidence; discard stale candidates, never mix versions of the same document or return unauthorized metadata. Fail closed if revalidation fails. Reuse existing scoped reads where possible. No external inference in DB transactions.
- Add safe timing instrumentation for embedding/search/fusion/overall latency as supported by existing instrumentation; no raw queries, document text or secrets in logs.

## Verification
- Unit tests: exact RRF arithmetic, overlap, disjoint lists, duplicates, ties, empty branches, candidate cap, preserved metadata and mode/warnings. Deterministic concurrency tests prove overlap without relying on fragile wall-clock thresholds. Test each branch failure, both failures, empty successful fallback, invalid input, authorization failure, timeout, caller cancellation and sibling cleanup.
- Disposable PostgreSQL integration as contextops_app: both branches honor identical filters, private/foreign/deleted/staged/superseded evidence excluded before limits; failed reindex preserves previous active evidence; concurrent activation/deletion or access revocation between branch reads and final revalidation cannot leak stale evidence. Verify separate sessions and no transaction held during inference.
- Run real pinned offline BGE + pgvector + FTS hybrid smoke with approved artifacts; report branch ranks and fused order for synthetic relevant/irrelevant evidence, warm branch and total latency (fixture size and measurement limits). Verify keyword fallback with unavailable embedding adapter. No new model downloads.
- Run focused tests, full Linux backend regression, Ruff lint/format, mypy, offline lock check, Compose validation and git diff --check. Report actual skips and whether covered separately. Reuse existing disposable harness; clean up only disposable resources, preserve approved caches.

## Manual verification (deferred)
Document exact disposable harness command in README. Expected: authorized relevant evidence ranks first on the controlled fixture, overlapping candidates receive both rank contributions, no duplicate IDs, keyword-only fallback works, authorization failures return no evidence. Do not start persistent development services or mark operator checks passed.

## Constraints and completion
No HTTP wiring, reranking, neighbor expansion, LLM calls, new dependencies or planned migrations. If schema/grant/dependency changes are genuinely required, stop and request approval; never edit applied migrations. Keep changes scoped and docs lean. Do not modify persistent data or commit/push. Stop after this task and report READY_FOR_REVIEW or BLOCKED with files, flow, decisions, actual test results, benchmark limitations and outstanding checks.
