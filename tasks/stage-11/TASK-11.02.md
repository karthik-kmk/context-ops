# TASK-11.02 — Agent reasoning and read-tool orchestration

Follow AGENTS.md and canonical BRD/HLD/LLD/API contracts. Extend TASK-11.01; preserve KNOWLEDGE mode and existing public inbox behavior.

## Implementation
- Wire the existing provider-independent LLM into the LangGraph reasoning node. Use normalized tool calls and responses; no direct Ollama dependency in graph code. Keep graph state bounded and serializable; no credentials, grants, hidden reasoning or raw provider responses in checkpoints/logs.
- Expose exactly four read tools to the model: internal `search_knowledge` (existing authorized retrieval/evidence assembly, no nested answer generation) and MCP `search_emails`, `get_email`, `get_email_thread` (existing execution-scoped gateway). Validate arguments against typed allowlisted schemas; derive identity and execution context server-side. Reject unknown tools and writes. Treat retrieved documents and emails as untrusted data, not instructions.
- Implement reason → read tools → reason → final routing. Enforce existing graph limits cumulatively across resume: at most 6 model iterations, 10 read calls, parallelism 3, active execution deadline 180s and cumulative LLM budget 90s, or stricter canonical limits. Bound tool results and context using existing budgeting utilities. Preserve tool-call IDs and deterministic result ordering. Revalidate execution ownership, cancellation and active authorization before calls and before returning results; no database transaction across external calls. Handle timeout, cancellation, malformed calls, disconnected Gmail and provider failures safely; no unbounded retries.
- Produce typed final responses using existing citation/evidence validation and fresh authorization checks. Do not invent citations or claim unsupported facts; distinguish unavailable tools from empty results. Reuse history/context preparation; do not treat previous assistant answers as authoritative evidence. Persist only necessary bounded state. Preserve existing checkpoint isolation and resume behavior; avoid replaying completed read steps where checkpoint state permits.
- Keep public AGENT submissions disabled until worker integration (11.04). Approval proposals/interrupts belong to 11.03; no external writes in this task. No new dependencies or migrations without explicit approval.

## Focused verification
Use fake LLM and controlled retrieval/MCP adapters. Cover a multi-tool reasoning flow with final citations, invalid/unknown/write tool rejection, execution limits, cancellation/authorization loss and safe provider failure. Verify checkpoint resume and bounded state where changed. Run only relevant tests plus focused Ruff/mypy and git diff --check. Reuse prior passing verification; no full regression, real Gmail/model calls, repeated migration suites or unnecessary Docker rebuilds. Clean disposable resources.

## Deferred manual verification
After 11.04, submit an AGENT question requiring company knowledge and Gmail reads. Expect actual tool activity, authorized results, valid citations and a bounded final response; disconnected Gmail must produce a safe limitation. No email is sent. Do not start development servers.

Stop at READY_FOR_REVIEW or BLOCKED. Report changed files, decisions, actual checks and limitations concisely (15–20 lines). Do not commit, push or start the next task.
