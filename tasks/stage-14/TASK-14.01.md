# TASK-14.01 — Chat frontend integration

Follow AGENTS.md and canonical BRD/HLD/LLD/API documents. Inspect existing frontend and actual backend contracts before implementation. Implement only this task.

## Scope
- Build protected /chat and /chat/:conversationId routes with a modern AI workspace layout, conversation history (pagination, date grouping, new/open/rename/delete), and KNOWLEDGE/AGENT mode selection for new conversations. Preserve immutable mode and existing auth, theme, knowledge and admin routes.
- Integrate actual conversation/message/execution APIs using existing typed client, cookie authentication and CSRF. Generate stable client_message_id for submission retries; prevent duplicate submissions and concurrent active executions. Restore history and active execution on reload. No private content in localStorage.
- Implement authenticated resumable SSE using actual event contracts: deduplicate durable events, reconnect with cursor, handle resync via authoritative snapshot, close streams on navigation/logout without cancelling execution. Explicit stop uses cancellation API. Ignore stale events and clear private state on account change. Show actual tool activity and waiting-for-approval state with action reference; full approval UI belongs to 14.03. Do not invent token streaming (currently absent).
- Render authoritative final messages, safe Markdown (no raw HTML), document/Gmail citations and unavailable-source states. Never display internal reasoning or secrets. Use existing design tokens, Geist, light/dark/system themes, accessible keyboard controls, responsive layout and restrained visual styling. Provide loading/empty/error states and recoverable failures. No mock production data.
- Reuse existing dependencies and conventions; request approval before adding dependencies or changing backend contracts/migrations. No unrelated refactoring.

## Verification
Run focused frontend tests for history and mode, idempotent submission, SSE reconnect/dedup/resync, final response and citations, approval wait, cancellation, logout/stale event isolation. Run frontend lint/typecheck and build once. Use controlled API fixtures for tests only. Do not start development servers or run full regression.

## Manual verification (deferred to Stage 15)
Open chat as employee, create both modes, submit a question, observe execution activity and final cited response, reload and reopen history, rename/delete, cancel an active execution, check approval wait and both themes. Expected: authoritative persisted messages, no duplicate sends or messages, no cross-account state, recoverable errors and responsive UI. Do not claim manual verification passed.

## Stop
Report actual changes, focused checks and blockers in 15–20 lines. READY_FOR_REVIEW or BLOCKED. No commit, push or next task. Preserve unrelated working-tree changes.
