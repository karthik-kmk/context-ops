# TASK-12.01 — Action management and approval APIs

Follow AGENTS.md and canonical BRD/HLD/LLD/DATABASE/API contracts. Reuse Stage 11 proposal persistence, canonical payload hashing, owner-scoped UoW and existing action tables. Implement only this task.

## Scope
- Implement authenticated POST/GET /api/v1/actions, GET/PATCH /api/v1/actions/{id}, POST /{id}/approve, /reject and /cancel under the same resource. Match canonical DTOs, pagination, error codes and status codes. Reconciliation belongs to 12.03.
- Manual compose creates a validated proposal, never sends mail. Support CREATE_EMAIL_DRAFT, SEND_EMAIL and REPLY_TO_THREAD with existing normalization and verified reply references; derive identity and connection from authenticated context. Enforce recipient/body/header limits and reject injection. No provider calls inside DB transactions.
- Owner-only list/detail with signed scoped cursors, active session/password checks, CSRF/origin for mutations and existing rate limits. Admin has no access to other employees' private payloads. Do not expose tokens or internal job IDs.
- POST creation uses scoped idempotency key and canonical fingerprint; replay returns existing result, conflict returns 409. PATCH requires expected_version_id and awaiting approval; append immutable version, recompute hash, preserve expiry. Never modify approved content.
- Approve/reject require exact current version_id and payload_hash. Lock authoritative action/owner/connection state using existing lock ordering; enforce active user, connection version, expiry and legal transitions. Atomic approval record, status, job/outbox and sanitized audit as specified. Duplicate identical decisions are idempotent; conflicting or stale decisions fail. Cancellation only before dispatch; protect worker-owned attempts. Rejection/cancellation must preserve consistent linked execution state and durable events; coordinate resume with existing graph contract, leaving worker implementation to 12.03.
- Keep actual Gmail writes and action dispatch disabled. Durable approved work must not be claimed/published to an enabled consumer prematurely; use existing feature gates or a narrow safe gate. Do not falsely mark success or resume an approved graph as completed. Document how 12.03 activates pending work.
- No new dependencies or migrations without explicit approval. If existing restricted grants/RLS/outbox constraints cannot support this safely, stop and request a narrowly scoped migration. Never edit applied migrations. No unrelated refactoring or frontend changes.

## Verification (lean)
Run focused action API/repository tests only: owner isolation, stale version/hash, edit immutability, expiry/disconnect, duplicate/concurrent approval, atomic job/outbox/audit, cancellation vs dispatch and disabled write path. Use restricted-role PostgreSQL integration for transactional/security behavior. Reuse prior successful results; no full regression, real Gmail, model calls or repeated unrelated builds. Run focused Ruff/mypy and git diff --check. Clean disposable resources; do not start development servers.

## Manual verification (deferred)
Authenticated Swagger: create proposal, list/detail, edit, reject stale approval (409), approve exact current payload (202 per contract), replay without duplicate job, reject/cancel another proposal. Other employee cannot access it. No Gmail writes occur. Record actual expected statuses per API contract.

Stop at READY_FOR_REVIEW or BLOCKED. Report actual checks and remaining limitations in at most 20 lines. Do not commit, push or advance tasks.
