# TASK-11.04 — Agent worker integration

Follow AGENTS.md and canonical HLD, LLD, DATABASE and API contracts. Complete only this task; reuse existing Stage 08 lifecycle and Stage 11 graph/proposal implementation.

## Implementation
- Enable authenticated AGENT submissions through existing conversation/message APIs, preserving idempotency, owner scope, one active execution, atomic job/outbox creation and KNOWLEDGE behavior. Route AGENT jobs to the existing interactive worker.
- Integrate graph execution with worker claims, lease/heartbeat, attempt fencing, cancellation, deadlines and checkpoint recovery. Never hold a business DB transaction across model or MCP calls. Revalidate execution ownership and active identity on resume and before publishing results.
- Persist authoritative final assistant message, validated citations, execution/job outcome and durable SSE events atomically using existing lifecycle conventions. Emit sanitized tool activity and approval events, not hidden reasoning, credentials or raw tool payloads. Preserve resumable SSE and existing API contracts.
- On approval interrupt, persist the waiting state and action reference, release worker resources and exclude waiting time from active execution budget. Handle checkpoint/business-state crash gaps idempotently. Cancellation/deactivation/deletion/disconnect must follow existing lifecycle rules and prevent unauthorized continuation. Keep approved dispatch disabled until Stage 12; no Gmail writes or public approval mutations in this task. Do not mark an unexecuted action successful or enqueue a live write.
- Reuse existing migrations, dependencies and infrastructure. Explain why prior verification reported 23 migrations when latest reported version was V022 (check actual migration inventory, including repeatables); do not edit applied migrations. If new migration/dependency is genuinely required, request approval first.

## Focused verification
Use controlled LLM/tool fixtures. Run only focused tests for AGENT submission/worker completion with citations, approval pause and recovery without duplicate proposals or writes, cancellation/stale attempt/owner isolation, and unchanged KNOWLEDGE routing. Exercise changed DB integration paths with the existing disposable harness; reuse prior successful migration and graph checks where unchanged. Run focused Ruff, mypy and git diff --check. No full regression, real model/Gmail calls, benchmarks or redundant builds. Clean disposable resources; do not start persistent development servers.

## Deferred manual verification
After local configuration and Stage 12 integration, submit an AGENT question using company knowledge and Gmail; expect durable tool events, cited final answer, or a persisted approval request with no unapproved write. Reload/reconnect to verify state recovery. Real Gmail, real model quality and full regression remain Stage 15 verification debt.

## Stop
Report implementation, changed files, actual focused test results, migration inventory explanation, limitations and READY_FOR_REVIEW or BLOCKED in at most 20 lines. No commit, push or next task.
