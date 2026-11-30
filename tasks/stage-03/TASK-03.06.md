# TASK-03.06 — Auth state, protected routes and employee management UI

## Objective
Complete the identity frontend using injectable mocked handlers before live API integration in TASK-03.07. Follow AGENTS.md and canonical docs (especially LLD and API_CONTRACTS). Preserve TASK-03.05 screens and existing theme/app shell.

## Implementation
- Introduce typed auth state and an injectable auth service boundary matching the canonical API DTOs. Represent initializing, unauthenticated, authenticated and error states explicitly. Default production behavior must fail closed; never simulate a successful production login or persist credentials/session tokens. Keep server identity in memory; avoid duplicate sources of truth.
- Wire existing login/change-password forms to this boundary. On successful login route to /change-password if required, otherwise /overview (or a validated internal intended destination). Successful password change clears auth state and requires fresh login. Back to sign in from mandatory change must clear the session through logout; handle failures safely. Add logout control and clear user-scoped state on logout/account change.
- Guard app shell routes; show loading during identity initialization, redirect anonymous users to /login, restrict mandatory-change users to allowed auth flows, and deny non-admin access to /admin/employees. Avoid redirect loops and open redirects. UI guards are not a security boundary.
- Add admin-only navigation and /admin/employees screen with employee list, loading/empty/error states, supported filters and cursor pagination per API contract. Show name, email, role, status and relevant timestamps. Use typed injectable employee service handlers for list/detail/create/change-role/reset-password/deactivate/reactivate. Do not make real HTTP requests yet.
- Add accessible create and lifecycle dialogs with validation, confirmation for sensitive operations, pending state and error handling. Refresh affected data after success. Respect backend self-operation restrictions and display server-style conflict errors; do not assume client checks enforce security. Show generated temporary password and expiry only in the immediate successful create/reset dialog; allow explicit copy, clear on close, never persist or log. No fake production employee records.
- Preserve light/dark/system themes, responsive layout, keyboard navigation, focus management and existing visual language. Reuse components and existing dependencies; ask before adding major dependencies. Use test fixtures/injected services for mock flows, not a production authentication bypass.

## Verification
Add focused frontend tests for initialization, anonymous redirect, authenticated navigation, mandatory password change, non-admin denial, admin access, logout, password change requiring relogin, service errors, employee pagination/filtering, lifecycle actions, duplicate submission prevention and temporary password clearing. Ensure existing tests pass. Run npm run lint, npm run typecheck, npm test, npm run build and git diff --check. No backend, database, migration or live API changes. Report actual results and blockers. Stop for developer acceptance; do not commit, push or start another task.

## Manual review and expected behavior
1. Start Vite and visit /overview and /admin/employees without a session: redirect to /login; no protected content flash.
2. Verify login/change-password layouts and theme switching remain intact. Valid production submission must report unavailable authentication until integration, not grant access.
3. Provide a reproducible test-only browser review procedure (isolated harness, no production bypass) for admin, employee and mandatory-change fixtures. Admin sees employee navigation and directory; employee cannot access it; mandatory-change user is redirected to /change-password.
4. In the isolated admin fixture exercise create, role change, reset, deactivate/reactivate, filters and pagination. Verify confirmation, pending/error states, updated rows and temporary password visible only in the immediate result dialog. Close dialog and verify secret is cleared.
5. Verify logout and successful password change return to login, protected routes cannot be reopened, keyboard focus and light/dark/system themes work. Report any manual checks that require the test harness rather than live backend.
