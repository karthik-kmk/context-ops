# TASK-13.02 — Operational readiness and backend integration review

Follow AGENTS.md and existing BRD/HLD/LLD/API/DATABASE contracts. Review current implementation only; do not redesign it.

## Scope
- Inspect Compose profiles, environment examples, startup documentation, Flyway gating through V027, private MCP networking, model mounts, worker queues, dispatcher and maintenance scheduling. Confirm configuration and wiring agree across services.
- Review liveness/readiness semantics, bounded shutdown, lease recovery, logging redaction and fail-closed authorization. Preserve existing behavior unless a blocking defect is found. Keep ACTIONS_ENABLED=false by default; never enable live writes for this task.
- Check that local startup instructions describe the actual required services, optional profiles, model prerequisites, Google OAuth configuration and consistent browser origin/callback settings. Never expose secrets or invent configuration values.
- Consolidate pending verification in existing README/operator documentation: real OAuth and Gmail reads/writes using a controlled account, reconciliation, model quality and latency, final lock-wait integration checks, full regression, manual browser flows, cleanup/retention, and production TLS. Provisional token streaming is deferred; durable SSE is sufficient for R1.

## Constraints
No new dependencies or migrations without approval. No AWS, CI, frontend changes, broad refactoring, live Gmail calls, or development server startup. Preserve existing working-tree changes.

## Verification
Reuse successful earlier verification. Run git diff --check and Compose configuration validation if configuration changed; run only targeted checks for actual runtime fixes. No full regression or repeated builds/database suites for documentation-only changes.

## Manual verification (deferred to Stage 15)
Follow documented startup steps with configured local services. Expect healthy dependencies, correct worker routing, private MCP access, recoverable outages and no external writes while actions are disabled.

## Completion
Report actual changes, checks and outstanding blockers in at most 15–20 lines. Stop at READY_FOR_REVIEW or BLOCKED. Do not commit, push or advance to Stage 14.
