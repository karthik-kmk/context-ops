# TASK-09.03 — Gmail client and email normalization

Follow AGENTS.md and existing HLD, LLD and API contracts. Reuse 09.01–09.02 OAuth/token lifecycle and HTTPX. Implement only this task.

## Requirements
- Define typed read gateway contracts and normalized email address, message, attachment metadata and thread models. Keep provider-specific JSON in the adapter; preserve opaque IDs, UTC timestamps, labels, unread state, sender/recipients, subject and snippet.
- Implement Gmail messages.list (query, labels, bounded page size and opaque provider page token), messages.get and threads.get. Fetch list metadata with bounded concurrency (initially 5); reuse HTTP client. Limit list to 50 and thread to latest 50 messages in chronological order; expose truncation/pagination explicitly. Do not fetch attachment bodies or replicate mailbox data.
- Parse nested MIME, base64url and charset safely; prefer plain text in multipart/alternative, avoid duplicated bodies and attachment content. Bound decoded body to 64 KiB and parsing depth/size; expose truncation. HTML-only messages must yield safe text; any returned HTML must be sanitized with remote images, scripts, active content and unsafe URLs blocked. If existing dependencies cannot safely sanitize HTML, return text only and report limitation; request approval before adding dependencies.
- Obtain tokens via existing owner-scoped token service; bind calls to connection version and revalidate active owner/connection before returning results. No external calls inside DB transactions. On definitive 401 allow one fenced refresh/retry; map revoked credentials to reconnect required. Bounded safe read retries for transient failures/429 with Retry-After within shared deadline (15s request, 30s overall). Preserve cancellation. Sanitize errors/logs; never expose tokens, raw provider errors or private message content in logs. No arbitrary URLs, link following or remote resource loading.
- Keep gateway replaceable by MCP adapter in Stage 10. No public inbox routes yet (09.04), writes, new migrations or dependencies without approval.

## Verification
Focused mocked HTTP and parser tests: pagination/query encoding, bounded concurrency, nested MIME/HTML-only/malformed encoding, oversized body/thread, attachment metadata only, 401 refresh once, 429/deadline, cancellation, revoked/disconnected/reconnected account races and cross-owner isolation. Reuse restricted-role harness for lifecycle checks as needed. Run focused pytest, Ruff, mypy and git diff --check. Do not rerun full regression. No real Google calls without operator configuration.

Manual verification deferred: after 09.04, connect a test Gmail account, list inbox, read message/thread, verify safe rendering and disconnect rejection.

Stop after implementation and focused verification. No dev servers, commit, push or next task. Clean disposable resources. Report actual checks, blockers and READY_FOR_REVIEW/BLOCKED in at most 15–20 lines.
