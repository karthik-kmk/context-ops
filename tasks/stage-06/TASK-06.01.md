# TASK-06.01 — Retrieval contracts and authorized vector search

## Objective
Implement the first retrieval branch using existing BGE embeddings and PostgreSQL pgvector. Follow AGENTS.md and canonical BRD/HLD/LLD/DATABASE/API documents. Inspect existing implementation before changing it.

## Scope
- Create feature-first retrieval domain/application contracts and repository port, following existing hexagonal conventions. Define typed query, caller context, visibility/document filters, bounded candidate limit, evidence candidate metadata (chunk/document/version IDs, content, heading, pages, position, rank and cosine score). No storage keys or secrets.
- Reuse the existing embedding port and pinned BGE query method, including query instruction, token validation and normalized 384-dimensional output. No silent truncation. Validate finite nonzero vectors. Keep inference outside database transactions and off the event loop; reuse the model instance with bounded concurrency. Do not load models at import time or introduce runtime downloads. Document explicit offline provisioning and warm-up approach for future API wiring.
- Implement parameterized exact cosine search using pgvector, default candidate limit 20, deterministic tie-break by chunk ID. Apply caller tenant, active identity, company/private ownership, nondeleted document, active version pointer and READY version predicates before ranking/LIMIT. Apply optional visibility and document ID filters as intersections, never authorization overrides. Use existing restricted app role and transaction-local caller scope; no worker/migrator privileges or RLS bypass. Inspect existing policies and grants; if changes are essential, stop and explain proposed narrow migration before implementing. No edits to applied migrations.
- Implement typed vector retrieval use case with short scoped read transaction, bounded input and typed embedding/database errors. No generative LLM, FTS, fusion, reranker, HTTP endpoint, frontend, HNSW or new dependencies in this task. Do not claim similarity is calibrated confidence.

## Automated acceptance
- Unit tests: query embedding method, input/vector validation, filter propagation, bounds, empty results, deterministic ordering and typed failure handling.
- Disposable real PostgreSQL integration tests with restricted app credentials: relevant vectors rank correctly, stable ties and limits; company documents visible to authorized employees; private owner only (including admin denial of another user's private docs); cross-tenant and inactive/missing identity denied; deleted, pending/processing, staged, failed and superseded versions excluded; failed reindex preserves old active results; filters cannot broaden access; unauthorized nearest neighbors cannot crowd out authorized candidates. Use fixtures with known vectors and existing Flyway harness, not metadata.create_all.
- Exercise actual pinned BGE query embedding offline and real pgvector retrieval in a disposable smoke, with a small relevant/unrelated fixture. Report latency separating cold model load, warm embedding and SQL search; do not extrapolate synthetic timings.
- Run relevant backend regression, Linux mypy, Ruff lint/format, offline lock check, git diff check. Report skips and separately executed checks. Remove disposable resources; preserve approved caches. Do not consume persistent ingestion jobs or modify persistent data.

## Manual verification (deferred)
Document reproducible disposable test/smoke commands and expected authorized evidence ordering. No Swagger/UI endpoint yet. Do not start development servers; operator checks remain pending until final project review.

## Stop condition
Report files, execution flow, decisions, actual verification results, timings, limitations and READY_FOR_REVIEW or BLOCKED. No automatic commit/push or next task. No unrelated refactors or new dependencies without approval. Keep documentation lean; update canonical docs only for necessary changes.
