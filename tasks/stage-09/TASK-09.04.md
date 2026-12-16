# TASK-09.04 — Inbox and email thread APIs

Follow AGENTS.md and canonical API/LLD documents. Read only relevant integration modules and tests. Implement this task only.

## Requirements
- Wire GET /api/v1/mail/messages, GET /api/v1/mail/messages/{id}, GET /api/v1/mail/threads/{id} to the existing Gmail read gateway via dependency injection.
- List supports INBOX/SENT/UNREAD/ALL, Gmail query syntax, limit default 20 max 50, opaque signed pagination cursor bound to tenant/user/connection ID/version and normalized filters. Follow canonical response contracts; never expose access tokens or raw provider pagination tokens. Reject tampered or mismatched cursors.
- Require active authenticated employee/admin acting on their own connection, mandatory password-change restriction and existing general rate limits. Never accept another user's connection identifier. Revalidate session and connection version before returning data, including after provider calls. No DB transaction held during network calls.
- Return typed normalized message/thread DTOs; preserve existing body and thread bounds, chronological thread ordering and truncation metadata. Plain text only, attachment metadata only. No remote image fetching, mailbox persistence, writes or LLM calls.
- Map disconnected/revoked connections, missing messages, invalid input, provider throttling, timeouts and outages to canonical sanitized problem responses. Do not log email content, credentials or sensitive query strings. Keep OpenAPI accurate.

## Verification
Extend existing focused Gmail tests/harness: list filters and pagination, details and threads, invalid input/cursor, cross-user and stale-version cursor rejection, missing/disconnected connection, reconnect/disconnect race during read, session revocation, sanitized provider errors and rate limits. Use mocked provider and restricted-role disposable DB where relevant. Run focused tests, Ruff, mypy and git diff --check; report actual results. Full regression and real Google checks deferred to stage end/operator review.

Manual (deferred): authenticated Swagger list/search, next page, message and thread; disconnect then verify reads fail. Expect bounded normalized data and no credential exposure.

## Constraints
No new dependencies/migrations without approval. No unrelated refactoring, frontend, MCP or email writes. Do not start persistent dev servers; clean up disposable resources. Stop with READY_FOR_REVIEW or BLOCKED; concise report (15–20 lines), actual tests and limitations. No commit/push or next task.
