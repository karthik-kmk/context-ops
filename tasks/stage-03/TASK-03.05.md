# TASK-03.05 — Login and Change Password UI

## Objective
Build the authentication screens for ContextOps using the existing React application and design system.

## Scope
- Read AGENTS.md and the relevant LLD, API_CONTRACTS and IMPLEMENTATION_PLAN sections.
- Implement `/login` and `/change-password` screens in the auth feature, following existing frontend conventions.
- Login: email, password, submit, accessible password visibility toggle, validation, loading and error states.
- Change password: current password, new password, confirmation, password policy guidance, validation, loading and error states. Confirmation is client-only unless the API contract specifies otherwise.
- Use existing theme tokens and typography; support light, dark and system themes, responsive layouts, keyboard navigation and accessible labels/errors.
- Keep screens separate from the authenticated application shell. Use typed submission boundaries and mocked responses in tests; do not simulate successful authentication in production or persist credentials.
- Follow canonical API field names and password rules. Do not trim passwords. Prevent duplicate submissions and avoid logging secrets.

## Out of scope
Live API integration, session provider, protected-route enforcement, employee management UI and backend changes. These belong to subsequent tasks. Do not add dependencies without approval or change migrations.

## Verification
Add frontend tests for rendering, validation, keyboard-accessible controls, pending submissions and success/error handling with mocked submission handlers. Run existing lint, typecheck, test and build commands. Report actual results and blockers.

## Manual testing and expected behaviour
1. Start the existing Vite development server. Open `/login`: standalone login form renders without the authenticated sidebar.
2. Open `/change-password`: current/new/confirmation fields and password guidance render.
3. Submit empty or invalid fields: accessible validation appears; invalid submission is prevented.
4. Enter mismatched new passwords: submission is prevented and a clear error appears.
5. Toggle password visibility and navigate using Tab: controls work and focus is visible.
6. Switch light/dark/system themes and resize the viewport: both screens remain readable and usable.
7. Confirm no credentials are stored in browser storage or logged. Live login is not expected to work until integration; test submission states using frontend tests.

Stop after this task. Report changed files, tests, manual verification instructions and any deviations. Do not commit, push or start the next task.
