# TASK-04.05 — Knowledge Library UI

## Objective
Implement the document management frontend using isolated fixtures and typed interfaces, ready for real API integration in TASK-04.06.

## References
Follow AGENTS.md and the canonical BRD, HLD, LLD, DATABASE, API_CONTRACTS and IMPLEMENTATION_PLAN documents. Inspect existing identity UI, theme, routing, and the implemented document API DTOs before coding. Report contract conflicts rather than inventing fields.

## Scope
- Add protected `/knowledge` and `/knowledge/:documentId` routes and Knowledge navigation. Preserve mandatory-password-change and session guards.
- Build a modern, responsive desktop-first library consistent with existing design tokens, typography, light/dark/system themes and accessible keyboard controls.
- Provide company/private views, name search, effective-status filtering, cursor pagination, loading/empty/error states and retryable reads. Keep filters and pagination coherent; discard stale responses.
- Add PDF upload dialog with name, description, visibility and file selection. Validate documented size/type constraints for UX only; server remains authoritative. Employees may upload PRIVATE only; admins may also upload COMPANY. Prevent duplicate submissions and retain the same idempotency key for an unchanged retry after an uncertain outcome.
- Display document details, active/latest version summaries and paginated version history. Distinguish effective document status from latest ingestion status; show active READY content during reindexing. Do not invent ingestion progress percentages.
- Provide download, delete, retry and reindex controls according to ownership, role and documented lifecycle rules. Confirm destructive operations; handle pending/conflict/error states. Use typed action handlers and stable idempotency keys for retry/reindex where required. Never imply success before handler confirmation.
- Use isolated test fixtures covering admin, employee, company/private ownership, pending/failed/ready/reindexing and inaccessible documents. Do not ship fixture data or mock authentication in production. Production handlers not yet integrated must fail safely, not simulate success.
- Do not persist document content, credentials or private metadata in browser storage. Clear feature state on identity change. UI permissions are convenience only, not a security boundary.

## Constraints
No real document API integration, backend changes, migrations, ingestion worker, or unrelated refactoring. Reuse existing components and dependencies; request approval for major new dependencies. Do not start development servers or background processes without explicit approval; operator owns server startup. Automated tests/builds are allowed. Do not commit, push or proceed to the next task.

## Automated verification
Add focused frontend tests for role-based upload/action visibility, form validation, duplicate submission prevention, search/filter/pagination, details/history, active versus latest status, confirmations, error recovery, stale responses and identity-state clearing. Run existing frontend regression tests, lint, typecheck and production build. Verify fixtures are excluded from production. Report actual results, skipped tests and blockers. Update README with concise fixture review instructions and any affected design documentation.

## Manual verification (deferred to final project review unless a critical issue requires immediate verification)
1. Start the isolated fixture environment using the documented operator command. Expect library navigation, list and detail views in both themes.
2. Review admin and employee fixtures. Expect only authorized controls, no cross-user private documents, and correct upload visibility choices.
3. Exercise upload, filters, pagination, history, download, retry, reindex and delete fixtures. Expect correct pending/success/error states, confirmation dialogs, and preserved active READY status during reindexing.
4. Check keyboard navigation, narrow viewport, empty/loading/error states and account switching. Expect accessible controls and no stale private state.
5. Stop the fixture server. No production API calls or persistent database changes are expected.

## Completion
Report implementation, files, execution flow, decisions, automated results, deferred manual checks, limitations and task status. Stop at READY_FOR_REVIEW or BLOCKED.
