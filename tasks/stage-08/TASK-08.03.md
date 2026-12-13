# TASK-08.03 — Conversational context and query rewriting

Follow AGENTS.md and existing LLD/API contracts. Reuse Stage 07 retrieval, prompt and LLM ports and Stage 08 repositories. Implement only this task.

## Requirements
- Load owner/tenant-scoped chronological history preceding the submitted user message; exclude current message, other conversations, deleted conversations and incomplete/failed assistant responses. Revalidate active identity. Release DB transaction before inference.
- Bound history to five recent turns and 1,000 tokens using existing conservative accounting; retain chronological order and whole messages where possible. Account for history in the total generation context budget. Never include inaccessible historical source metadata; do not treat prior answers as authoritative evidence.
- Implement a typed contextual query resolver: skip rewriting for standalone questions or empty history; use existing LLM abstraction for ambiguous follow-ups. Treat history and user text as untrusted data. Validate rewritten query against existing search length/token limits; preserve intent and explicit constraints. Never let model output change authorization scope or retrieval filters.
- On classified rewrite timeout, unavailable provider or invalid output, use original query within the shared execution deadline. Propagate cancellation and authorization/integrity failures. No unbounded retries.
- Integrate reusable conversational answer preparation with existing grounded answer use case: retrieve fresh authorized evidence using resolved query; answer original question with bounded history as context only. Preserve citation validation, abstention and fresh source authorization. Keep stateless Ask behavior unchanged. Leave worker execution, SSE and lifecycle orchestration to 08.04.
- No new dependencies, migrations, models, downloads or unrelated refactoring without approval.

## Verification
Focused automated tests: standalone bypass, contextual follow-up, history ordering/budget/current-message exclusion, cross-user isolation under restricted role, malicious history, invalid rewrite and timeout fallback, cancellation, preserved filters, fresh evidence and stateless Ask compatibility. Run relevant Ruff and mypy checks; report actual results and skips. Use fake provider for deterministic tests; real model evaluation remains pending. Do not start persistent development servers. Clean disposable resources.

Manual verification (deferred): ask about a policy, then ask a contextual follow-up; expect fresh citations and no other conversation's history. Independent questions should not require rewrite inference.

Stop after this task. No commit/push. Report READY_FOR_REVIEW or BLOCKED in 15–20 lines, including tests, limitations and files changed. Full regression at stage end.
