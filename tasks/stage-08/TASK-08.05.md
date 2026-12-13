# TASK-08.05 — Conversational RAG final verification

Follow AGENTS.md and existing API/LLD contracts. Reuse existing harnesses and results; avoid redundant tests and documentation.

## Scope
- Verify authenticated KNOWLEDGE conversation creation, submission, durable outbox delivery, interactive worker processing, atomic answer/citation persistence, history and contextual follow-up with fresh authorized evidence. Use disposable infrastructure and existing fixtures.
- Verify idempotent replay, concurrent submissions, duplicate delivery, expired lease recovery, cancellation/finalization and deletion races; stale workers must not publish. Verify SSE reconnect/replay, terminal events, ownership and session revocation; no DB transaction held while waiting or inferring. AGENT remains disabled.
- Verify fresh V020 and V019→V020 upgrade with preserved data, restricted dispatcher/worker permissions, cross-user/tenant isolation and no unauthorized citation metadata. Do not edit applied migrations.
- If approved qwen3:4b is installed and reachable, run a small real-model HTTP/worker smoke including standalone question, contextual follow-up and no-answer case; record actual model, latency, citation support and abstention. Check runtime context accounting against reported token counts; do not claim exact accounting if unavailable. Reuse Stage 07 evaluation fixtures and finish outstanding checks only where practical; distinguish smoke from full quality evaluation. No model downloads. If unavailable, report real-model verification pending, not passed.
- Run full backend/frontend regression once, relevant opt-in suites not already verified against unchanged code, Ruff, Linux mypy, frontend lint/typecheck/build, lock/Compose validation and git diff --check. Verify deployment configuration and actual interactive worker path using disposable services. Record skipped checks and reasons.

## Constraints
No new features, dependencies or migrations without approval. No provisional token streaming or physical cleanup in this task. No persistent-stack mutations or development servers; clean up disposable resources, preserve approved caches. Fix only evidenced significant defects; report blockers rather than expanding scope.

## Manual verification (deferred)
Using existing README runbook: create a conversation, submit a question, observe execution/SSE completion, reload history, ask a follow-up, cancel a pending execution, delete conversation. Expect persisted authorized citations, resumable events, no duplicate answers and inaccessible deleted conversations. Do not mark manual checks passed.

## Completion
Update existing runbook only if needed. Report in 15–20 lines: changes, actual test results, real-model status, migration/security results, outstanding Stage 07/08 checks, blockers and READY_FOR_REVIEW or BLOCKED. Stop; do not commit, push or start Stage 09.
