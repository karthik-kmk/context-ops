# TASK-09.02 — Gmail token refresh and connection lifecycle

Follow AGENTS.md and existing API/LLD/database contracts. Reuse 09.01 encryption and OAuth adapters. Implement only this task.

## Requirements
- GET /api/v1/integrations: owner-scoped connection status and safe account metadata; never return credentials.
- Internal access-token provider: reuse valid tokens, refresh within 60 seconds of expiry, serialize concurrent refreshes per connection with bounded waits. Recheck identity, connection version and status before returning or persisting tokens. No network calls inside database transactions. Preserve refresh token when provider omits replacement; encrypt any replacement with fresh nonce and existing AAD contract.
- Classify invalid_grant as reconnect required; transient failures remain retryable with bounded timeouts. Do not expose provider secrets or raw errors.
- DELETE /api/v1/integrations/gmail: authenticated CSRF/origin-protected idempotent disconnect. Atomically invalidate connection/version, remove credentials and invalidate outstanding OAuth states/grants and undispatched dependent actions as required by existing lifecycle contracts. Preserve dispatched/uncertain outcomes. Attempt provider revocation outside transaction; local disconnect must remain effective on provider failure. Prevent stale refresh/callback from restoring disconnected credentials; serialize reconnect/revocation safely and document provider-side revocation limitations.
- Reuse existing audit, rate limiting, RLS and error conventions. No new dependencies or migrations without approval; report permission gaps rather than bypassing RLS.

## Verification
Focused tests with mocked Google responses and restricted-role disposable PostgreSQL: valid token reuse, expiry, concurrent refresh, rotation/omission, invalid_grant, transient failure, disconnect/reconnect races, stale callback/refresh fencing, cross-user isolation, revocation failure and no secret exposure. Run Ruff, mypy and diff checks. Full regression at stage end.

Manual (deferred): connect account, inspect safe status, refresh expired access, disconnect and confirm subsequent reads require reconnect. Real Google consent remains pending.

Stop with READY_FOR_REVIEW or BLOCKED; concise report (15–20 lines), actual tests and limitations. Do not commit/push or start next task. Do not start persistent development servers.
