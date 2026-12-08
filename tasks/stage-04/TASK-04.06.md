# TASK-04.06 — Knowledge Library API Integration

## Objective
Connect the Knowledge Library and document detail UI from TASK-04.05 to the real document APIs implemented in TASK-04.03–04.04.

## Implementation
- Follow AGENTS.md and the canonical API_CONTRACTS, LLD and DATABASE documents. Inspect existing backend routes, DTOs and frontend identity HTTP utilities before coding.
- Wire list, detail, version history, upload, download, delete, retry and reindex to the real `/api/v1/documents` endpoints. Match actual contract fields, cursor semantics and status codes; do not invent response shapes.
- Reuse same-origin session cookies, fresh CSRF tokens for mutations, and existing safe RFC 9457 error handling. Do not manually set multipart Content-Type; let the browser supply the boundary. Preserve idempotency keys for unchanged requests after uncertain outcomes; never automatically replay mutations.
- Handle binary downloads safely, including authorized errors, safe filenames and object URL cleanup if used. Never expose internal storage paths.
- Refresh relevant list/detail/history after confirmed mutations; preserve filters and handle deleted documents, stale responses, account switches and session expiry. Keep active READY and latest ingestion states distinct. If polling is needed, bound it to visible pending/processing documents and cancel it on unmount/account change; avoid overlapping requests.
- Replace production placeholder handlers; keep fixtures isolated from the production bundle. No new dependencies, migrations or backend changes unless explicitly approved. Report contract gaps rather than silently changing architecture.

## Automated verification
Add focused tests using the existing frontend test infrastructure for all eight API mappings, multipart fields, CSRF, idempotency, binary download/error handling, 204 responses, authorization and session expiry, stale responses and account changes, refresh and polling cleanup (if applicable). Run npm test, lint, typecheck, build and git diff --check; verify fixture data is absent from production output. Run relevant backend regression checks if backend changes are approved. Report actual results and any untested live behavior.

## Manual verification (deferred to final project review)
Operator starts backend with migrations through V018 applied and Vite on 127.0.0.1:5173. Admin can list company/private documents, upload PDFs, open details/history, download and delete; employee sees company metadata and own private documents, cannot manage company documents or access others' private documents. Retry/reindex require suitable disposable fixtures until ingestion exists. Expected: uploaded documents remain PENDING, errors are actionable, replay creates no duplicates, and account switching reveals no prior private data. Do not mutate persistent data to manufacture READY/FAILED fixtures.

## Stop condition
Do not start development servers without explicit approval. Do not commit, push or begin TASK-04.07. Report files, execution flow, decisions, test results, limitations and deferred manual checks, then stop for review.
