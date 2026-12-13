# TASK-08.01 — Conversation and message persistence

Read AGENTS.md and relevant existing LLD, database and API contracts. Implement only this task.

## Scope
- Inspect existing agent schema (conversations, messages, message_citations, executions) and scoped UoW/RLS. Reuse existing migrations and conventions; do not edit applied migrations.
- Implement typed conversation/message domain and repository ports with PostgreSQL adapters in the agent module. Support create, owner-scoped list/detail, rename, logical delete and paginated chronological message history; persist user/assistant messages and authoritative citation metadata using existing schema. Preserve immutable mode (KNOWLEDGE/AGENT), stable ordering and tenant/user ownership. Historical citations must not grant access to currently unauthorized sources.
- Use caller-scoped transactions, parameterized queries and existing cursor conventions. Reject deleted/inactive/cross-user/cross-tenant access, including admin access to other users' private chats. Keep execution submission, cancellation orchestration, API routes, LLM calls and SSE for later tasks. Do not expose a deletion path that bypasses existing execution/action safety requirements; if necessary defer deletion mutation to the lifecycle task and report it.
- No new dependencies or schema changes without approval. No unrelated refactors.

## Verification
Focused unit and disposable restricted-role integration tests: create/read/list/rename, stable pagination, message/citation persistence, rollback, ownership isolation, deleted/inactive access. Verify logical deletion safety if implemented. Run focused lint/type checks where available; report skipped checks accurately. No persistent-stack changes or development servers. Full regression at stage end.

Manual verification (deferred): create two employee conversations through future API; each employee sees only their own history; renamed title persists; deleted conversation is inaccessible.

Stop after this task. No commit/push. Report in 15–20 lines: changes, tests actually run, blockers, READY_FOR_REVIEW or BLOCKED. Preserve outstanding Stage 07 verification as pending; do not repeat it here.
