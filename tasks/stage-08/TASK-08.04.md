# TASK-08.04 — Knowledge execution lifecycle and SSE

Follow AGENTS.md and existing API/LLD contracts. Build on 08.01–08.03. Implement only this task; AGENT processing remains disabled.

## Requirements
- Wire KNOWLEDGE jobs to the existing Celery interactive queue and durable outbox. Enable dispatch only when a compatible worker is ready; preserve ingestion behavior. Reuse lease, heartbeat, recovery and fencing patterns. Resolve owner from trusted persisted state and revalidate active identity and conversation before work. Never hold a DB transaction during retrieval or LLM inference.
- Use the existing conversational answer pipeline with a shared bounded execution deadline. Atomically persist final assistant message, authoritative citations, terminal execution/job state and durable final event after fresh authorization/version and claim checks. Duplicate delivery, stale claims and cancellation must not create duplicate messages or overwrite terminal state. Classify failures safely; bounded retries only where safe.
- Implement execution detail, cancellation and conversation deletion endpoints per API contract. Enforce owner/tenant scope, session, CSRF/origin for mutations and rate limits. Cancellation is cooperative but fences final publication; deletion immediately hides conversation/history, cancels active work and invalidates undispatched actions using existing safety contracts. Never imply cancellation of already dispatched external actions. Preserve required audit/retention behavior; defer physical cleanup to reliability stage.
- Implement authenticated SSE endpoint using persisted ordered events, scoped resume cursor/Last-Event-ID, replay without gaps, heartbeat and periodic authorization checks, bounded concurrent streams and safe disconnect cleanup. No DB connection held while waiting. Follow existing SSE contract; final committed result is authoritative. If streaming deltas are supported, use existing Valkey transient event design with attempt/sequence, reset/resync semantics; never expose unvalidated citations, private reasoning or raw provider output. Prefer lifecycle progress plus validated final answer over unsafe raw JSON token streaming; document any deferred delta support explicitly.
- Keep search/ask and ingestion independent of interactive worker availability. Use existing configuration and lifecycle conventions. No new dependencies or schema/grant changes without approval; report any required changes as blockers.

## Focused verification
Use existing disposable harness and deterministic fake LLM. Test submission through actual worker/outbox to terminal message/citations/events; duplicate delivery, stale lease/recovery, cancellation and deletion races during generation/finalization, revoked identity or evidence, failure and timeout, cross-owner/tenant access, SSE replay/reconnect/heartbeat/auth revocation and cleanup. Verify no duplicate terminal publication and no unauthorized metadata. Run focused regression for chat/answer and affected worker paths, Ruff, mypy and git diff --check. Do not repeat full Stage 07 evaluation or full regression now. No persistent stack mutation or development servers; disposable resources must be cleaned up.

## Manual checks (deferred)
Submit a knowledge message, observe progress and final answer with citations, reconnect SSE, cancel another execution, delete a conversation and verify it is inaccessible. Expected: one authoritative final result per successful execution, no final answer after cancellation wins, no cross-user access.

## Stop
Report actual tests, skips, blockers and changed files in 15–20 lines. Do not commit, push or start 08.05. Manual verification and real-model evaluation remain pending.
