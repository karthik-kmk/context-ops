# TASK-03.03 — Authentication and session APIs

## Objective
Implement the authentication backend using the identity repositories and password adapter from TASK-03.01–02.

## Context
Follow AGENTS.md and the identity sections of HLD.md, LLD.md, DATABASE.md and API_CONTRACTS.md. Inspect existing migrations, grants, repository contracts and bootstrap implementation before coding. Canonical docs govern DTOs and behavior; report conflicts rather than silently changing them.

## Scope
- Implement GET /api/v1/auth/csrf, POST /api/v1/auth/login, POST /api/v1/auth/logout, GET /api/v1/auth/me and POST /api/v1/auth/change-password.
- Use existing Argon2id adapter; generic invalid-credential responses, dummy verification for unknown users, bounded hashing off the async event loop. Never log credentials or tokens.
- Generate opaque session tokens using secrets.token_urlsafe(32); store only SHA-256 digests. Enforce 24h absolute and 2h idle expiry, throttled touch, active tenant/user checks and revocation. Revalidate current identity on each authenticated request. Use trusted AuthContext and existing scoped Unit of Work. No client-supplied tenant/user context.
- Handle concurrent password changes, login and session issuance safely; prevent stale credential verification from creating a valid session after a password change or deactivation. Revoke all sessions atomically on password change and require fresh login. Logout revokes current session and clears cookie.
- Implement HttpOnly SameSite=Lax session cookie, Secure for HTTPS; explicit local HTTP development configuration only. Signed double-submit CSRF with pre-auth nonce and session binding/rotation, constant-time validation and allowed-origin checks for unsafe requests. No-store on auth responses. Follow documented CORS policy.
- Enforce mandatory password change: only me, csrf, change-password and logout are allowed until changed. Validate current and new passwords per canonical policy.
- Implement documented login rate limits using Valkey with atomic counters and expiry, account and trusted client IP keys, generic errors, no raw credentials in keys. Fail closed for login if limiter unavailable. Do not trust arbitrary forwarded headers.
- Add explicit request/response DTOs, authentication dependencies and RFC9457 error responses per API contracts. Wire through app factory/DI; preserve health endpoints and hexagonal boundaries.
- Use existing narrow database functions and grants. If session issuance, password update, revocation or audit requires new privileges, stop and propose a minimal forward migration/security function for approval. Never edit applied migrations, use privileged runtime credentials or weaken RLS. Do not implement employee administration (03.04).
- Update README with local authentication testing and explicit persistent administrator bootstrap instructions. Do not initialize or change persistent credentials automatically. No frontend changes.

## Automated verification
Add unit and real PostgreSQL/Valkey integration tests covering successful login/me/logout/password change, invalid credentials, inactive identities, expired/revoked sessions, token digest storage, touch throttling, mandatory change restrictions, CSRF missing/invalid/cross-session/origin rejection, cookie flags and rotation, rate limiting and limiter outage, rollback and concurrent password-change/session issuance, cross-tenant/user isolation, secret-free responses/logs and restricted runtime privileges. Exercise actual HTTP endpoints using disposable infrastructure. Run existing regression harness, Ruff lint/format, mypy, uv lock --check and git diff --check. Report actual results and skips.

## Manual verification and expected behavior
Provide exact runnable commands and a disposable bootstrap/API review workflow (PowerShell curl.exe cookie jar or equivalent), with dummy credentials and CSRF header handling. Do not put real passwords in shell history or commit cookie jars. Include:
1. Start disposable services, migrate and bootstrap admin; health returns 200.
2. Fetch CSRF token; login with correct credentials returns documented success and session cookie. Incorrect credentials return generic 401.
3. GET me with cookie returns correct identity without secrets; without cookie returns 401.
4. Unsafe request without valid CSRF or from disallowed origin is rejected.
5. Logout with valid CSRF; old cookie no longer authenticates.
6. Login again, change password; all prior sessions invalidated, old password rejected, new password works. Respect rate-limit windows in manual checks.
7. Demonstrate mandatory-change account restrictions using disposable fixtures; verify expiry and rate limiting via automated tests or controlled disposable checks.
8. Confirm Flyway validation, readiness, disposable cleanup and no unintended persistent DB changes.

## Completion
Report files, execution flow, engineering decisions, database changes, actual test results, exact manual commands/expected outcomes, blockers and READY_FOR_REVIEW status. Stop after this task; no commit, push or next task.
