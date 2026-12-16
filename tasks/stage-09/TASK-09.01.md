# TASK-09.01 — Google OAuth and secure credential storage

Follow AGENTS.md and canonical BRD/HLD/LLD/DATABASE/API contracts. Implement only this task; inspect relevant existing integration migrations and ports first.

## Scope
- Implement employee-owned Gmail connection and OAuth state repositories using existing schema, scoped UoW and RLS.
- Implement POST /api/v1/integrations/gmail/connect and GET callback per API contract. Require active authenticated identity, CSRF/origin for initiation, cryptographically random single-use state, PKCE S256, 10-minute expiry, session/tenant/user binding, fixed configured redirect URI and safe fixed frontend redirect. Reject replay, expiry, mismatched session and provider errors. Consume state atomically before exchange; no network calls inside DB transactions.
- Request offline access with gmail.readonly and gmail.compose only. Verify granted scopes and provider account identity using approved Google endpoints; do not infer identity from untrusted callback parameters. Recheck active identity and connection generation before persisting; prevent stale concurrent callbacks overwriting newer connections. Preserve existing refresh token only when verified same account and safe under contract; otherwise require reconnect.
- Encrypt access and refresh tokens with AES-256-GCM, unique random nonce per encryption, authenticated context binding tenant/user/connection and credential purpose. Master key outside repo/database, validated configuration; never log tokens, OAuth codes, state, PKCE verifier or secrets. Protect stored verifier as appropriate. No plaintext credentials in API responses. Fail closed on tampering or missing key.
- Keep OAuth HTTP client injectable, bounded timeouts, sanitized errors, no arbitrary provider URLs or redirects. Reuse approved dependencies; ask approval before adding crypto dependency or forward migration. Never edit applied migrations.
- Document minimal Google Cloud setup (Gmail API, consent screen/test users, web OAuth client, exact callback URI, env variables and key generation). Verify current Google requirements before asserting them; no real credentials in fixtures. Real consent flow deferred until operator configuration.

## Verification
Focused automated tests with fake Google provider and disposable restricted-role PostgreSQL: successful callback, encrypted roundtrip and tamper rejection, state expiry/replay/session mismatch, denied consent, missing scopes/token, concurrent/stale callbacks, cross-user isolation, rollback and sanitized errors. Ruff/mypy and relevant Compose validation. No full regression until stage end. Report any untested cases explicitly.

## Boundaries
No refresh orchestration, disconnect, inbox, MCP, mail writes or frontend implementation. No persistent stack changes, automatic commits/pushes or advancement. Manual verification deferred: configure Google test account, connect via consent and confirm owner-only connection and encrypted storage. Never claim real OAuth passed without actual consent flow.

Report READY_FOR_REVIEW or BLOCKED in 15–20 lines with files, decisions, tests and limitations.
