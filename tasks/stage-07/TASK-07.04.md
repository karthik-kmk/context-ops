# TASK-07.04 — Knowledge Ask API

## Objective
Expose the existing stateless grounded answer use case through POST `/api/v1/knowledge/ask`.

## Requirements
- Follow AGENTS.md and canonical API/HLD/LLD contracts; inspect only relevant modules. Reuse existing search API conventions, DTOs, caller context, filters, validation and dependency wiring.
- Wire AnswerQuestion, retrieval, prompt builder and configured LLM lifecycle through bootstrap. Reuse provider instances; no inference on ordinary health checks, no runtime model downloads or hosted fallback. Search must remain available when generation is unavailable.
- Enforce active authenticated session, mandatory password change restriction, origin/CSRF and documented rate limits before expensive work. Validate query, filters and context limits before inference. Never accept caller identity or evidence from client input.
- Return documented structured status, answer, authoritative citations and retrieval warnings. Empty evidence returns safe abstention without inference. Preserve partial answers and bounded repair behavior. Recheck session and evidence authorization/current versions before returning; fail closed on stale or revoked evidence. No DB transaction held during inference.
- Apply a shared 120-second request deadline including retrieval, generation and repair, respecting narrower existing provider limits. Propagate cancellation and release resources safely. Map invalid input, unavailable dependencies, invalid model output and timeouts to canonical sanitized problem responses; no raw prompts, provider bodies or secrets in logs/errors. Do not silently change existing API contracts.
- Stateless only: no conversation persistence, streaming endpoint, frontend work, new dependencies or migrations. Update OpenAPI and existing concise runbook as necessary.

## Focused verification
Use deterministic fake LLM and existing disposable integration harness. Cover successful/partial/insufficient answers, citation metadata, invalid request, missing/expired session, mandatory password change, CSRF/origin, rate limit, private/cross-tenant/deleted/stale evidence, revocation during inference, repair exhaustion, provider unavailable, timeout/cancellation and search availability during LLM outage. Exercise real restricted-role authorization where applicable. Run focused tests, Ruff and diff check; Linux mypy if available. Full regression and real Ollama evaluation are reserved for 07.05. Report actual results and skips.

## Manual verification (deferred)
With operator-started stack and configured Ollama, authenticate in Swagger and submit an answerable question and an unrelated question. Expect 200 with valid citations for supported claims and safe abstention for insufficient evidence. Invalid input returns 422; unavailable LLM returns documented sanitized error while search still works. Do not start persistent development servers.

## Stop
Report READY_FOR_REVIEW or BLOCKED in at most 15–20 lines: implementation, changed files, tests/results, limitations and blockers. No commit, push, next task or unrelated refactoring.
