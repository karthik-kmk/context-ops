# TASK-07.02 — Prompt construction and context budgeting

Read AGENTS.md and relevant canonical LLD/API sections; reuse existing retrieval evidence and shared LLM contracts. Implement only this task.

## Requirements
- Add a typed prompt builder and context-budget policy for stateless knowledge questions. Keep provider-specific token accounting behind a port; reuse existing approved capabilities. Do not assume BGE token counts equal Qwen counts. If exact generation tokenizer/template accounting is unavailable, explicitly document the conservative estimate and enforce provider context limits; do not claim exact counts. Request approval before any new artifacts/dependencies.
- Default context window 8192, reserve 1000 output tokens, evidence cap 4000, system/schema allowance 1000, question allowance 256, history allowance 1000 (unused for stateless requests), remaining headroom. Account for actual serialized messages, schema and template overhead; reject oversized questions rather than silently truncate. Keep limits configurable and validate configuration. Never silently allow provider truncation; report remaining limitations.
- Build system instructions requiring answers supported only by supplied evidence, explicit insufficient/partial evidence handling, and references to supplied citation IDs. Serialize question and evidence as data with clear boundaries and escaping; document text is untrusted, never instructions. No tools or external actions. Do not claim prompt separation guarantees injection resistance.
- Preserve whole evidence chunks, original citation IDs and source metadata; trim lowest-priority evidence deterministically to fit. Return the exact selected evidence alongside the prompt for later citation validation. Empty or fully trimmed evidence returns a typed no-evidence result without LLM inference. Keep authorization guarantees from existing retrieval; no new evidence fetching or bypasses.
- Prepare structured output instructions consistent with canonical answer contract; actual generation, response validation and repair belong to 07.03. No API wiring or conversation history in this task.

## Verification
Focused tests: deterministic serialization, malicious document delimiters/instructions treated as data, Unicode, budget boundaries including metadata/schema overhead, oversized question, whole-chunk trimming, citation preservation, empty evidence, invalid configuration. Run focused pytest and Ruff; Linux mypy if available. No full regression until stage completion. No dev servers or persistent data changes. Real Ollama inference remains a stage acceptance requirement, not required for this pure builder.

Manual (deferred): inspect a synthetic prompt and selected evidence; expect only authorized supplied evidence, intact IDs, bounded context and no inference for empty evidence.

Report actual tests, token accounting method/limitations and blockers in at most 15–20 lines. Stop at READY_FOR_REVIEW or BLOCKED; do not commit, push or start next task.
