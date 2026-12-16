# TASK-10.02 — Gmail read tools and backend MCP client

Follow AGENTS.md and canonical BRD/HLD/LLD/API/DATABASE contracts. Implement only this task. Reuse Stage 09 and 10.01 implementation; inspect existing interfaces before changes.

## Scope
- Expose exactly the three read tools `search_emails`, `get_email`, `get_email_thread` through private FastMCP Streamable HTTP. Typed inputs/results, canonical structured errors and warnings; no writes or model calls.
- Reuse Gmail HTTP and MIME normalization logic through a clean shared boundary without importing backend internals into the standalone service. Avoid duplicate implementations. Preserve opaque IDs, bounded pagination, metadata concurrency <=5, max 50 messages, 64 KiB body limit, plain text and attachment metadata only. No remote resource fetching or mailbox persistence.
- Implement backend MCP client behind existing read gateway port for execution-scoped agent reads. Preserve existing public inbox APIs and their authorization semantics; do not fabricate agent executions for inbox reads. Authenticated discovery, explicit tool allowlist and compatible schemas; fail closed on mismatch. Reuse transport safely without sharing employee credentials or request headers across calls.
- Resolve owner/session or authorized execution and active connection via existing backend lifecycle; issue fresh operation- and payload-bound RS256 grants per call, bind access-token fingerprint, pass token only through protected request headers. MCP independently validates and atomically consumes grant before provider I/O. Never expose credentials/grants in tool arguments, results or logs. Revalidate owner/execution/connection version before returning results. No DB transaction across network calls.
- Preserve bounded provider retries, shared deadlines (15s provider request, 30s overall), cancellation and sanitized error mapping. On definitive provider 401, backend may perform one fenced refresh and retry with a fresh grant within original deadline; no retry of consumed grant. No arbitrary provider URLs. Local private HTTP only; production TLS remains required.
- No new dependencies or migrations without approval; no unrelated refactors, frontend or write tools.

## Verification (lean)
Run only focused new tests for three read tools and backend client, using controlled provider fixtures and existing MCP verification infrastructure where needed. Cover successful normalized results, pagination, grant/payload/token mismatch, replay rejection, cross-owner or stale connection rejection, timeout and safe 401 refresh. Exercise actual SDK transport at least once using disposable infrastructure. Reuse prior successful checks; run lint/type checks for changed code and git diff --check. No full regression, real Google consent, benchmarks or repeated suites. Clean disposable resources; do not start persistent development servers.

## Manual verification (deferred)
With configured Google account and authorized execution, invoke each read tool through backend MCP client. Expect normalized owner-only data; invalid/replayed grant rejected before Gmail I/O. Existing inbox endpoints remain functional. Record real Google verification as pending, not passed.

## Stop
Report changed files, execution flow, decisions, actual checks/results and limitations in 15–20 lines. READY_FOR_REVIEW or BLOCKED. Do not commit, push or advance tasks.
