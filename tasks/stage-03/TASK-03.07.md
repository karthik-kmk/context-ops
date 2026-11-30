# TASK-03.07 — Real identity frontend/backend integration

## Objective
Connect the existing authentication and employee UI to the real FastAPI identity APIs. Preserve the isolated browser fixture for tests only.

## Context
Follow AGENTS.md and canonical BRD, HLD, LLD, DATABASE, API_CONTRACTS and IMPLEMENTATION_PLAN. Read existing backend routes, frontend interfaces and Compose configuration before implementation. Tasks 03.01–03.06 are accepted. Do not redesign the UI or identity architecture.

## Implementation
- Implement typed HTTP adapters for all five auth and seven employee endpoints using existing frontend ports. Use canonical request/response schemas, cursor/filter parameters and RFC 9457 error codes. Handle 204 without JSON parsing.
- Use a same-origin Vite development proxy for `/api/v1` to the local backend on port 8000, unless the existing documented configuration already provides an equivalent safe approach. Document the production same-origin deployment requirement; no cloud deployment now. Use one consistent browser hostname, preferably 127.0.0.1. Verify actual origin validation with the proxy; configure explicit allowed origins rather than disabling checks or forging Origin headers.
- Use browser-managed HttpOnly session cookies; never store credentials, session tokens, CSRF tokens or temporary passwords in persistent browser storage. Fetch CSRF tokens as required, refresh after authentication transitions and attach X-CSRF-Token to mutations. No blind retries of mutations or automatic replay after ambiguous failures.
- Wire initial `/auth/me`, login, logout and password change to real adapters. Preserve loading/fail-closed states, mandatory password change, fresh sign-in after password change, route guards, role changes and session expiry handling. Distinguish unauthenticated 401 from service/network failure; handle 403 codes appropriately. Clear private UI state on logout/account changes; ignore stale responses from prior sessions. Do not weaken backend authorization.
- Wire employee list/detail/create/role/reset/deactivate/reactivate to real APIs. Refresh affected data after successful mutations, preserve filters and cursor semantics, handle conflicts and rate limits. Show temporary password only in the existing result dialog; clear on close/account change. Never log sensitive payloads.
- Keep fixture isolated from normal dev and production builds. No new dependencies without approval. No unrelated backend changes; report contract/configuration blockers before making architectural changes.

## Persistent local setup (operator only)
Inspect and document exact commands for the existing Compose startup, Flyway validation/migration and administrator bootstrap. Persistent database was previously V014; V015 is pending unless already applied. Verify current state rather than assuming. Use existing Flyway startup gate and restricted roles. Never edit applied migrations, reset volumes, use `down -v`, or overwrite existing users. Explicitly document AUTH_TENANT_SLUG, CSRF secret, allowed browser origins and local HTTP cookie settings; keep secrets in ignored local configuration. Bootstrap slug must match configured tenant slug. Existing administrator must remain unchanged. PostgreSQL host mapping 5433:5432; API 8000; web 5173. No persistent migration, bootstrap or server startup by Codex without explicit approval; developer executes documented commands manually. Do not start or leave development servers running. Temporary verification servers require explicit approval and must be stopped after use.

## Verification
Add mocked HTTP contract tests covering all adapters, CSRF rotation, cookies/request options, 204, error mapping, pagination and sensitive data handling. Test login/session restore, mandatory change, logout failure, expired session, admin/employee navigation, stale responses and employee lifecycle using real adapters with mocked HTTP. Run existing frontend lint, typecheck, tests, build and git diff --check. Run relevant backend tests if backend code changes are approved. Report actual results, skipped checks and blockers. No live verification claims without execution.

## Manual review — developer runs servers
1. Stop fixture server. Follow documented persistent setup; expect Flyway V015 or later approved version, backend readiness 200, no loss of existing data. Bootstrap administrator interactively if needed using configured tenant slug. Never share passwords or cookie values.
2. Start normal Vite server; open 127.0.0.1:5173. Anonymous user redirects to login; invalid credentials show safe error; valid administrator reaches overview; refresh retains session.
3. Open employee directory; create employee, inspect one-time password locally, verify list/detail/filter/pagination, change role and restore, reset password, deactivate/reactivate. Verify persistent nonsecret user fields in DBeaver on port 5433 and sanitized audit metadata. Do not query or share hashes or session digests.
4. In separate incognito window sign in as employee with latest temporary password. Expect mandatory change route and no shell; change password, expect fresh login; sign in with new password. Employee admin route denied and navigation hidden. Verify backend rejects unauthorized API access with correct code.
5. Logout; refresh and direct protected URL redirect to login. Verify expired/revoked session and backend unavailable behavior safely using disposable tests or controlled local review; no destructive persistent changes. Check browser network for real API calls, no credential persistence and no fixture data.

## Completion gate
Report changed files, decisions, exact operator commands, automated results and manual expected behavior. Stop at READY_FOR_REVIEW. Do not commit, push, start next task or claim manual acceptance. Stage 03 final security verification is TASK-03.08.
