# TASK-07.03 — Structured answers and citation validation

Follow AGENTS.md and existing design contracts. Build on TASK-07.01/02. Do not implement the HTTP ask endpoint yet.

## Requirements
- Implement a typed stateless grounded-answer use case using existing retrieval, prompt and LLM ports. Preserve authorized filters and retrieval warnings. Empty selected evidence returns INSUFFICIENT_EVIDENCE without inference.
- Validate structured output strictly against existing answer schema: ANSWERED, PARTIAL, INSUFFICIENT_EVIDENCE. Require meaningful answer text and citations for substantive answers; partial answers identify missing information; abstention must not assert unsupported facts. Reject unknown citation IDs, inconsistent status/fields and malformed output. Resolve source metadata exclusively from selected evidence, never model-supplied document/page metadata. Deduplicate citations deterministically.
- Prompt for claim-level evidence references and explicit abstention; validate inline references against selected evidence and structured citations where the existing contract supports them. Do not claim that reference validation proves semantic entailment.
- Allow at most one bounded repair for invalid structured output, using the same evidence and context budget; never expand access or accept unvalidated output. On repeated invalid output return a typed safe failure, not a fabricated answer. Distinguish insufficient evidence from provider failure. Preserve cancellation and shared deadline; no automatic hosted fallback.
- Freshly revalidate selected evidence authorization and active version before returning any generated answer. If evidence became stale or inaccessible, discard generated text and citations and fail closed using existing typed errors. Do not hold database transactions during inference. Reuse existing scoped revalidation mechanisms.
- No new dependencies, migrations, model downloads, unrelated refactors or API changes. Exact Qwen token accounting/runtime enforcement and real inference remain stage-final verification items.

## Focused tests
Use deterministic fake LLM and existing retrieval fixtures: valid answered/partial/abstention; empty evidence skips inference; malformed JSON/schema, fabricated or trimmed citation IDs, inconsistent references/status; repair success and exhausted repair; timeout/cancellation/provider failure; authorization/version changes during generation; no leaked raw output or sensitive content in errors/logs. Run affected unit tests and Ruff; report actual results. Defer full regression and real inference to stage completion.

## Manual verification (deferred)
Inspect representative valid, insufficient-evidence and invalid-citation cases; expect only validated answers with authoritative source metadata, safe abstention or typed failure. No development servers or persistent stack changes.

## Stop
Report READY_FOR_REVIEW or BLOCKED in 15–20 lines: changes, tests, limitations. Do not commit, push or start next task.
