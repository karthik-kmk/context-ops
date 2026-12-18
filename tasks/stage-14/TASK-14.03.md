# TASK-14.03 — Action approval and execution UI

Follow AGENTS.md and canonical API/LLD. Inspect existing frontend and action API contracts first. Preserve prior stages and unrelated changes.

## Scope
- Protected actions list/detail routes with pagination, status, loading, empty and error states; integrate navigation and chat approval events.
- Display exact immutable proposed payload (operation, recipients, subject, body, reply context), version and status. Support manual draft/send/reply proposals where existing API permits, and edits only while awaiting approval.
- Approve/reject using authoritative version ID and payload hash; explicit confirmation for external writes. Cancel only where permitted. Stable idempotency keys for retried mutations; prevent duplicate clicks. On conflict refresh authoritative state and require fresh confirmation, never silently approve changed content.
- Show execution progress, confirmed provider outcome, failure, expiry and UNCERTAIN states. Offer read-only reconciliation when eligible; never offer resend for uncertain outcomes. Refresh active actions with bounded polling or existing SSE, stop on unmount/session change. Restore pending approvals after reload; refresh chat after decision through existing monitor.
- Use existing typed HTTP/auth/CSRF helpers, safe plain-text rendering, session isolation and stale-request cancellation. Match current light/dark design and accessible keyboard controls. No mock production data.

## Constraints
Frontend only; no new dependencies, migrations or backend contract changes without approval. Keep ACTIONS_ENABLED=false. No live Gmail calls, dev servers, full regression or unrelated refactoring. If contract blocks a feature, report rather than invent it.

## Verification
Focused frontend tests for exact approval binding, stale version conflict, duplicate submission prevention, pending approval restoration, uncertain reconciliation without resend, and session isolation. Run focused tests, lint, typecheck, build and git diff --check. Reuse existing results where applicable.

Manual verification deferred to Stage 15: controlled account proposes/edits/approves/rejects/cancels actions; exact payload visible; stale approval blocked; chat resumes and provider outcome shown; uncertain state offers reconciliation only; both themes and account switching safe.

Stop with concise READY_FOR_REVIEW or BLOCKED report, actual checks and limitations. No commit, push or next task.
