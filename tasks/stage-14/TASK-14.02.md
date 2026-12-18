# TASK-14.02 — Gmail integration and intelligent inbox

Follow AGENTS.md and canonical BRD/HLD/LLD/API contracts. Inspect existing frontend and actual backend DTOs before implementing. Preserve Stage 14.01 and unrelated changes.

## Scope
- Implement protected Integrations and Inbox routes with real Gmail connection status, OAuth connect/reconnect and confirmed disconnect. Follow documented 127.0.0.1/Vite proxy callback flow; never expose credentials or tokens. Refresh status on return from OAuth and handle safe errors.
- Build modern split-pane inbox with Inbox/Sent/Unread/All filters, Gmail search, cursor pagination, message/thread detail, chronological messages, sender/recipient metadata, timestamps and attachment metadata. Render plain text safely; no raw HTML, remote images or attachment downloads. Handle disconnected, loading, empty, expired cursor, rate limit and provider unavailable states.
- Provide on-demand AI shortcuts (summarize thread, ask about email, prepare reply) through existing Agent chat submission contracts. Use supported context fields only; otherwise use a user-visible editable prompt with opaque message/thread reference and existing authorized tools. Never send or create drafts directly; approval UI is 14.03. No fabricated AI summaries or unsupported mailbox mutations.
- Reuse existing authenticated HTTP/CSRF helpers, session isolation, routing, design tokens and light/dark themes. Discard stale responses on account/filter/thread changes; clear private data on logout. Avoid automatic replay of mutations. Accessible keyboard navigation and responsive layout.

## Constraints
Frontend only; no backend contract changes, migrations or new dependencies without approval. No live Gmail calls, dev servers, full regression or unrelated refactoring. Keep ACTIONS_ENABLED=false.

## Focused verification
Test connection/disconnect and error states, inbox filtering/pagination and stale response handling, safe thread rendering, AI shortcut handoff and session isolation using controlled fixtures. Run focused frontend tests, lint, typecheck and build; git diff --check. Do not repeat successful checks unnecessarily.

## Manual verification (deferred to Stage 15)
Connect controlled Gmail account, browse/search/paginate inbox, open thread, launch Agent shortcut, disconnect and verify private data disappears. Expect actual provider data, safe text rendering, correct conversation handoff, no external write and consistent themes.

Report actual checks, files, decisions and blockers concisely (15–20 lines). Stop at READY_FOR_REVIEW or BLOCKED. Do not commit, push or advance.
