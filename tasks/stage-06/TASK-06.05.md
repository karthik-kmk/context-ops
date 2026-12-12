# TASK-06.05 — Evidence assembly

## Objective
Turn ranked hybrid retrieval results into bounded, authorized, citation-ready evidence. Follow AGENTS.md and canonical BRD/HLD/LLD/API/database contracts. Reuse existing retrieval contracts and adapters; keep changes scoped.

## Implementation
- Add typed evidence assembly use case and result contracts. Consume reranked candidates (or existing RRF fallback), preserving original ranks, scores, retrieval mode and warnings.
- Select 5–8 relevant chunks by default (configurable, not a minimum guarantee). Prefer distinct relevant sections/topics without sacrificing strong evidence; deterministic ordering and tie handling. Do not invent topics or confidence scores.
- Expand selected anchors by adjacent positions ±1 only within the same authorized active READY document version. Batch neighbor reads in a short caller-scoped transaction; enforce tenant, ownership, visibility, deletion, active identity/version and requested document filters. Never cross version or document boundaries. Bound expansion and avoid N+1 queries.
- Deduplicate by chunk identity and remove demonstrably overlapping source spans where reliable provenance exists. Do not remove distinct evidence merely because text is similar; preserve source text and attribution. If reliable overlap metadata is absent, retain text rather than guess offsets.
- Enforce configurable evidence budget (initial 4000 tokens per LLD) including serialized evidence labels and metadata. Reuse existing offline tokenizer behind a port as a provisional estimate; document that BGE token counts are not guaranteed to match the future generation model. No silent truncation or fabricated citations. Prefer whole chunks; skip candidates that cannot fit, allow fewer results or empty evidence. Bound total returned chunks, including neighbors, by configured maximum. Preserve anchor priority and deterministic neighbor ordering.
- Return stable evidence identifiers, document/version/chunk IDs, document name, heading path, page references (unknown remains unknown), text, anchor/neighbor provenance and available ranking metadata. Neighbor-only hits must not inherit invented scores. No storage keys or sensitive internal metadata.
- Revalidate all selected evidence against current authorization and active READY versions in a fresh scoped read before return. Drop stale evidence and dependent neighbors; fail closed on authorization/integrity errors. Do not hold DB transactions during model/tokenizer work. Preserve cancellation and existing timeout semantics.
- Keep this internal; HTTP wiring is TASK-06.06. No new models, dependencies, migrations, frontend work, or LLM calls. Request approval if a genuine blocker requires scope changes.

## Automated verification
- Unit tests: deterministic selection, duplicate anchors/neighbors, reliable overlap handling, diverse relevant sections, empty results, budget exact boundary and overflow, Unicode, unknown pages, fallback metadata, no invented scores, and cancellation.
- Restricted-role PostgreSQL tests: same-version neighbors only, document filters, private/cross-tenant isolation, deleted/staged/superseded exclusion, failed reindex preserving old active evidence, concurrent activation/deletion/access revocation between retrieval and final assembly, and authorization failure propagation. Verify bounded batched reads.
- Run focused tests and Linux backend regression, Ruff lint/format, mypy, offline lock check, Compose validation and git diff --check. Report actual counts, skips and reasons. Measure assembly latency and evidence token counts on a representative synthetic fixture; distinguish estimates from measurements.
- Use disposable infrastructure only; clean it up and preserve approved caches. Do not consume persistent jobs or start development servers.

## Manual verification (deferred)
Document exact focused verification command and expected behavior in existing README/runbook: relevant anchors and authorized adjacent chunks, no duplicates, evidence within configured budget, correct citation metadata, stale evidence excluded. Do not mark operator checks passed.

## Completion
Report files, execution flow, engineering decisions, database changes, actual automated results, manual steps, limitations and READY_FOR_REVIEW or BLOCKED. Stop; no commit, push or next task.
