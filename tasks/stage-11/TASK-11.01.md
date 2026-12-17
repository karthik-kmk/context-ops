# TASK-11.01 — LangGraph foundation

Follow AGENTS.md and canonical HLD, LLD, DATABASE and API contracts. Implement only this task. Reuse existing agent execution, LLM and persistence abstractions.

## Implementation
- Add LangGraph core and PostgreSQL checkpointer integration. Request approval before adding dependencies; pin compatible open-source versions, including compatibility with the checkpoint schema established by V009.
- Define typed, bounded, serializable graph state per execution: execution/conversation identity, question, bounded history/messages, evidence, tool results, proposal ID, approval/outcome, counters, final response and safe error. No credentials, raw grants or private reasoning traces.
- Build graph foundation with prepare_context, reason and terminal paths; define extension points for read tools and approval interrupts in subsequent tasks. Use deterministic fake nodes for foundation tests; do not expose unfinished agent execution publicly.
- Use execution ID as checkpoint thread identity, not conversation ID. Derive identity from trusted execution context, never caller-supplied checkpoint selectors. Enforce tenant/owner authorization before checkpoint access and resume; prevent concurrent execution of the same graph. Preserve existing KNOWLEDGE flow.
- Use existing PostgreSQL checkpoint tables and restricted role, with explicit lifecycle-managed connections/pool. Flyway owns schema; never invoke runtime setup that creates or alters tables. If compatibility or permissions require a migration, stop and request approval; never edit applied migrations.
- Establish shared limits: six LLM iterations, ten read calls, at most three concurrent reads, one proposal, 180-second active execution deadline and 90-second LLM budget, with approval waiting excluded from active time. Enforce applicable limits now and expose guards for subsequent nodes. Cancellation and deadline failures must be safe and bounded.
- Keep LangGraph behind the agent application boundary. No actual Gmail calls, action dispatch, frontend changes or enabling AGENT submissions yet.

## Verification (minimal)
- Focused tests: deterministic graph completion, checkpoint persistence/resume with disposable PostgreSQL, cross-owner/execution isolation and bounded termination/cancellation. Reuse existing harness and successful prior checks. Verify restricted checkpoint access and schema compatibility; no full regression, model calls or repeated Docker builds unless needed.
- Run focused Ruff, mypy and git diff --check. Report actual results and any skipped checks. Clean disposable resources; do not start persistent development servers.

## Manual verification (deferred)
Later, execute an authorized agent workflow, interrupt/resume and confirm isolated checkpoints and bounded execution. Expected: correct execution resumes without leaking another user's state. No public agent workflow is enabled by this task alone.

Stop at READY_FOR_REVIEW or BLOCKED. Report in 15–20 lines: implementation, files, flow, decisions, database changes, tests, manual expectations, limitations. No commit, push or next task.
