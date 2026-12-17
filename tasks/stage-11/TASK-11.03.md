# TASK-11.03 — Action proposals and approval interrupts

Follow AGENTS.md and canonical BRD/HLD/LLD/DATABASE/API contracts. Implement only this task; reuse Stage 11 graph and existing action schema.

## Requirements
- Add typed internal model proposal tools `propose_email_draft`, `propose_send_email`, `propose_reply` mapped to canonical action types. Strictly validate recipients, subject, plain-text body and reply references per contracts. Derive identity and connection from authorized execution, never model input. Verify reply thread/message and recipients using authorized Gmail reads. Treat retrieved content as untrusted. No attachments or external writes.
- Persist one proposal per execution with immutable version, canonical payload hash, owner/tenant/connection binding, expiry (24h), and sanitized audit metadata. Reuse existing action tables and application ports. Atomically enforce ownership, active execution/connection and proposal uniqueness; make checkpoint replay idempotent and reject conflicting payloads. No external calls inside database transactions.
- Integrate a proposal node and LangGraph interrupt. Persist proposal before interrupt; recover safely across the persistence/checkpoint gap without duplicate proposals. Store only bounded necessary state, no tokens or chain of thought. Use existing execution-scoped checkpoint authorization and locking. Release worker/DB resources while waiting; exclude approval wait from active execution budgets.
- Resume using authoritative persisted decision and exact action/version/hash, never trust resume input as authorization. Reject stale, expired, cancelled or unauthorized decisions. Rejection terminates safely; approved path hands off to a typed Stage 12 dispatch boundary without executing Gmail writes or claiming success. Preserve cancellation and disconnect semantics. Public AGENT submissions remain disabled until 11.04; approval APIs and real dispatch belong to Stage 12.
- Preserve KNOWLEDGE mode, read-only agent behavior, existing inbox and execution limits. Count proposal tool use within bounded orchestration; allow at most one proposal. Do not expose Gmail write tools to the model.

## Verification (lean)
Run focused tests for proposal validation, owner isolation, replay/crash-gap idempotency, interrupt/resume, rejection/expiry and absence of external writes. Exercise changed persistence with a focused restricted-role PostgreSQL test if needed; reuse prior successful migration checks. Run focused Ruff/mypy and git diff --check. No full regression, real model/Gmail calls or redundant builds. No new dependencies or migrations without explicit approval; never edit applied migrations.

## Manual verification (deferred)
With controlled fixtures, propose a reply, observe persisted exact payload and paused execution, resume after a persisted rejection or approval. Expect one proposal across replay, rejection terminal, approval pending dispatch, zero Gmail writes. Public API verification follows 11.04/Stage 12.

Stop at READY_FOR_REVIEW or BLOCKED. Report actual checks and remaining limitations in 15–20 lines. Do not start persistent servers, commit, push or advance tasks. Clean disposable resources.
