# TASK-12.02 — Gmail MCP write tools and secure dispatch adapter

Follow AGENTS.md and canonical BRD/HLD/LLD/DATABASE/API contracts. Reuse Stage 09–12.01 implementations. Implement only this task.

## Scope
- Add exactly three write tools to private FastMCP: create_draft, send_email, reply_to_thread. Preserve the three existing read tools and public inbox behavior. Keep write tools out of model-facing tool registry.
- Implement typed backend write adapter restricted to authoritative approved actions, not arbitrary model/user tool calls. Revalidate active owner, connection/version, approval version/hash, expiry, execution/action binding and worker-owned attempt before issuing grant. No external calls inside DB transactions. Do not activate dispatch or resume jobs yet.
- Extend existing RS256 grant validation and durable replay ledger for writes: bind operation, tenant/user, connection/version, action/version, execution where applicable, exact canonical payload hash, operation key, stable RFC Message-ID, token fingerprint, audience/issuer, expiry and JTI. Independently validate normalized payload and recompute hash in MCP before atomic grant consumption and provider call. Reject mismatch/replay; never trust model-supplied approval. Keep discovery separate and credentials out of logs/checkpoints/results.
- Reuse shared Gmail HTTP code where appropriate, but do not inherit automatic read retries for writes. Build plain-text MIME with Python email library, validate recipients/header injection/limits per contracts, no attachments or arbitrary URLs. For replies verify authorized thread/message and recipient/header context, set threadId and appropriate In-Reply-To/References/subject. Use Gmail drafts.create or messages.send as appropriate. Stable Message-ID supports later reconciliation, not guaranteed deduplication.
- Return typed confirmed/not-executed/unknown outcomes with sanitized errors and provider IDs where available. Treat ambiguous transport failures, cancellation after possible dispatch, malformed success and ambiguous provider failures as UNKNOWN; never blindly retry. Only definitive pre-dispatch/auth rejection may be eligible for bounded retry by later worker policy. Preserve existing deadlines and private network boundary.
- No worker activation, approval API redesign, reconciliation implementation, frontend, new dependencies or migrations without explicit approval. If existing restricted grants/ledger cannot support this safely, stop and request narrow approval. Do not edit applied migrations.

## Verification (minimal)
Use controlled provider fixtures, not real Gmail. Focus on actual SDK write transport, approved exact payload success, wrong operation/hash/version or replay rejected before provider call, MIME/reply correctness, and ambiguous send outcome with no retry. Run focused Ruff/mypy and git diff --check for changed code; no full regression or repeated unchanged DB verification. If migration approved, verify affected restricted-role path. Clean disposable resources; do not start persistent development servers.

## Manual verification (deferred)
After Stage 12.03 and operator OAuth configuration, approve an exact controlled draft/send/reply and verify provider IDs and audit outcome; rejected/stale approvals must not write. Do not perform live sends now.

Report changed files, actual focused checks, limitations and READY_FOR_REVIEW or BLOCKED in at most 20 lines. Do not commit, push or advance tasks.
