# TASK-08.02 — Conversation APIs and Message Submission

Follow AGENTS.md and canonical API/LLD/database contracts. Reuse TASK-08.01 repositories and existing identity, UoW, error, rate-limit and outbox infrastructure. Read only relevant files.

## Implement
- POST/GET /api/v1/conversations, GET/PATCH /api/v1/conversations/{id}, GET/POST /api/v1/conversations/{id}/messages. Match canonical DTOs, pagination, status codes and Location headers. Keep mode immutable; do not enable AGENT execution before its implementation.
- Require active authenticated owner, mandatory password-change gate, CSRF/origin for mutations, scoped signed cursors and existing rate limits (message submission 10/min plus general limit). Hide inaccessible/deleted conversations; sanitize errors.
- Submit user message with client_message_id UUID and canonical content limits. Atomically persist message, initial execution and required durable job/outbox records per existing design. Recheck identity/ownership inside transaction; enforce one active execution per conversation under concurrency. Identical replay returns existing receipt/execution; conflicting payload or another active execution returns 409. No duplicate messages/jobs on retry. Roll back all writes on failure. Do not dispatch to an unavailable consumer; use existing gated delivery or keep durable pending work
 until 08.04. Do not invent a second queue mechanism.
- Expose typed OpenAPI contracts. Defer deletion/cancellation orchestration, query rewriting, generation, SSE and frontend integration to later tasks. No new dependencies or migrations without approval; report any schema/grant blocker instead of bypassing RLS.

## Verification
Focused API and disposable restricted-role PostgreSQL tests: create/list/detail/rename/history, owner and tenant isolation, deleted/inactive access, CSRF, validation/rate limit, stable pagination, concurrent identical replay, conflicting replay, concurrent distinct submissions, rollback of message/execution/job/outbox. Verify no external inference or broker calls inside transaction. Run focused Ruff/mypy and git diff --check; full regression at stage end. Do not start persistent dev servers; clean disposable resources.

## Manual (deferred)
Swagger: create KNOWLEDGE conversation, rename, list/history, submit message (202 and execution reference), replay same ID (same execution), conflicting submission (409), other employee access (404). Pending execution is expected until processing is implemented.

Stop after this task. Report actual checks, skips and blockers in 15–20 lines; READY_FOR_REVIEW or BLOCKED. No commit/push or next task.
