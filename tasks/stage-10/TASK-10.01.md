# TASK-10.01 — Gmail MCP foundation and execution grants

Follow AGENTS.md and existing HLD, LLD, DATABASE and API contracts. Implement only this task.

## Scope
- Create standalone `apps/gmail-mcp` Python service using official MCP SDK FastMCP, stateless Streamable HTTP `/mcp`, private Compose network, non-root runtime, no published host port. Separate service discovery authorization from tool execution authorization.
- Request approval for exact SDK version/license and any new dependencies or forward migration/grants before changes. Do not edit applied migrations. Reuse existing grant ledger where feasible.
- Implement backend grant issuer and MCP verifier: asymmetric RS256, pinned algorithm/key, issuer/audience, subject, tenant/user, connection/version, execution, operation, jti, iat/exp (60s), access-token fingerprint; reserve action/version/payload hash/operation key fields for later writes. Validate required claims and operation binding, reject expired or malformed grants. Keep private signing key backend-only; public verification key MCP-side. No secrets in logs, prompts, tool arguments or results. Use protected service transport; document local transport limitations and production TLS requirement.
- Atomically consume execution grant jti before provider operation with durable replay protection; narrowly scoped role/function, no access to private mailbox credentials or unrelated tables. Backend checks current owner/connection/execution before issuing. Fail closed on ledger outage. No Gmail calls or write tools yet. Discovery must not consume execution grants. Avoid fake production tools.
- Configure lifecycle, bounded timeouts and safe errors. Preserve existing backend behavior and Stage 09 gateway. No unrelated refactors.

## Verification (lean)
Focused tests only: valid grant, wrong signature/audience/operation/token binding, expiry, concurrent replay, ledger failure, unauthorized discovery and MCP initialization over disposable internal transport. If migration needed, verify fresh and previous-version upgrade with restricted role. Run focused lint/type checks and Compose validation. Do not rerun full regression or start persistent development servers. Clean disposable resources.

## Manual (deferred)
Document minimal startup and authenticated initialization commands in existing operator docs. Expected: private service reachable only by authorized client; invalid grants rejected. Real Gmail testing remains pending.

Stop after implementation. Report actual results, blockers and deferred checks in at most 15 lines. No commit, push or next task.
