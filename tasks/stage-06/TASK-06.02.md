# TASK-06.02 — Authorized PostgreSQL full-text retrieval

## Objective
Implement the internal lexical retrieval branch alongside TASK-06.01 vector retrieval. Follow AGENTS.md and canonical design documents; inspect existing contracts, migrations and tests before editing.

## Implementation
- Extend existing typed retrieval contracts with a keyword search port/use case and PostgreSQL adapter. Reuse caller context, filters and evidence metadata; keep lexical scores distinct from cosine scores. Default candidate limit 20; enforce existing bounds.
- Use the existing generated English tsvector (heading A, content B) and GIN index. Use parameterized `websearch_to_tsquery('english', ...)`, `@@` and `ts_rank_cd`; deterministic descending score then chunk ID ordering. Handle blank input consistently with existing validation and stop-word/punctuation-only queries as empty results. No embedding or LLM calls. Do not silently add substring matching or change tokenization.
- Apply tenant, active caller, company/private owner visibility, document deletion, active READY version and requested document/visibility filters in SQL before ranking/limiting. Use caller-scoped short transactions and existing restricted app role/RLS. Never return staged, superseded or unauthorized chunks. Lexical retrieval must not depend on embedding model availability or revision compatibility. Preserve previous active evidence during failed/pending reindex.
- Keep branch independently callable for TASK-06.03; no fusion, reranking, API wiring or frontend changes. No new dependencies or migrations planned; report a blocker before introducing either. Do not edit applied migrations.

## Automated acceptance
- Unit tests: validation, bounds, filter forwarding, empty results, typed failures, no embedding dependency.
- Real disposable PostgreSQL integration: keyword/phrase matching, English stemming, heading weighting using controlled fixtures, stable ties, stop-word/punctuation-only input, parameterization with hostile input, document and visibility filters, private owner/admin denial, cross-tenant denial, deleted/staged/superseded exclusion, failed reindex preservation, unauthorized high-ranking rows cannot displace authorized top-k. Verify under restricted contextops_app, not superuser. Check existing GIN index and query plan on a representative fixture; do not require index use on tiny tables or claim enterprise performance.
- Run backend regression, focused integration harness, Linux mypy, Ruff lint/format, offline lock validation and git diff --check. Report actual counts, skips, measured SQL latency and fixture size. Reuse existing harness; clean disposable resources; leave persistent stack untouched.

## Manual verification (deferred)
Document exact focused harness command and expected keyword ranking, empty stop-word results and authorization behavior in existing runbook. No development servers; disposable automated harness allowed. Manual checks remain pending, not passed.

## Completion
Report changed files, execution flow, engineering decisions, DB/dependency changes, actual automated results, manual instructions, limitations and READY_FOR_REVIEW or BLOCKED. Stop after this task; no commit, push or next task.
