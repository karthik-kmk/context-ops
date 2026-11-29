# ContextOps — Implementation Plan

Version 1.0 | Approved stage sequence | R1 local-first

## Purpose
Build ContextOps incrementally, with working deliverables, automated tests, code understanding and developer-led manual verification at every stage. This is a sequence of implementation milestones, not a sprint schedule or a commitment to dates.

## Governing references
Read root `AGENTS.md` before every task. Use `docs/BRD.md`, `docs/HLD.md`, `docs/LLD.md`, `docs/DATABASE.md` and `docs/API_CONTRACTS.md` for requirements and contracts. Report conflicts before implementing affected work. Detailed TESTING.md is deferred; testing is not deferred.

## Stage roadmap

| Stage | Scope and deliverables | Completion gate |
|---|---|---|
| 01 — Project foundation | Monorepo, Python/React skeletons, local Compose, configuration, logging and health endpoints | Applications start locally; lint and smoke tests pass; developer understands startup flow |
| 02 — Database foundation | PostgreSQL 17, pgvector, Flyway, restricted roles, SQLAlchemy sessions/UoW, initial migrations and integration fixtures | Clean migration and repeat startup succeed; ORM mappings and transaction rollback verified; no ORM DDL |
| 03 — Identity | Bootstrap admin, login, opaque sessions, CSRF, employee management, RBAC and RLS; login/admin UI | Two employees isolated; password change, revocation, last-admin protection and negative authorization tests pass |
| 04 — Document management | PDF validation, storage port/local adapter, document/version metadata, upload/list/download/delete, knowledge UI; durable ingestion job creation | Authorized upload/download and immediate logical deletion verified; private/company access and idempotency tested |
| 05 — Ingestion | Celery/Valkey, outbox dispatcher, Docling, structure-aware chunking, BGE embeddings, staged indexing, retry/reindex | Real PDF becomes READY with correct pages and vectors; failed reindex preserves active version; duplicate jobs and deletion races tested |
| 06 — Hybrid retrieval | Authorized exact vector and FTS search, RRF, optional MiniLM reranker, evidence DTOs, search endpoint | Real queries return relevant evidence; compare vector and hybrid baseline; zero authorization leakage; degraded modes tested |
| 07 — Grounded generation | LLM provider port, Ollama adapter and fake adapter, context budget, citation validation, abstention, standalone ask endpoint | Local model answers from evidence; unsupported questions abstain; invalid citations rejected; initial quality and latency measured |
| 08 — Conversational RAG | Conversations/messages/citations, bounded history, durable executions, SSE provisional tokens and final messages, chat UI | Create/reopen chats, contextual follow-ups, reconnect, cancel and duplicate submission verified; history is not treated as evidence |
| 09 — Gmail integration | OAuth code + PKCE, encrypted credentials, refresh/reconnect/disconnect, Gmail REST adapter and integration UI | Controlled account connects; real read operations and token lifecycle verified; credentials never exposed; no writes |
| 10 — Custom MCP | Official SDK, Streamable HTTP, discovery/allowlist, three read tools, signed grants, replay ledger, backend client and inbox APIs/UI | Real inbox search and threads through MCP; no LLM for normal reads; invalid/replayed grants and cross-user access rejected |
| 11 — Agent orchestration | LangGraph, Flyway-owned checkpoints, internal RAG tool, MCP reads, bounded reasoning, persisted action proposals and approval suspension | Agent combines Gmail and knowledge; proposal is reviewable; no external write path exposed to model; resume/replay tested with fakes |
| 12 — Actions and approvals | Immutable versions, exact hash approval, dedicated action worker, three Gmail write tools, outcome persistence, approval UI | Controlled real draft/send/reply succeed only after approval; stale/concurrent approvals rejected; uncertain sends never blindly retried |
| 13 — Reliability and recovery | Harden leases/fencing, outbox recovery, checkpoint handoffs, reconciliation, retention and cleanup | Fault injection verifies recovery from broker/worker failures and ambiguous provider outcomes without duplicate dispatch |
| 14 — Frontend integration and polish | Complete overview, chat, inbox, knowledge, actions, integrations, settings/admin; responsive desktop-first light/dark themes | Full workflows usable; accessibility, error/loading/empty states, cache isolation and reconnect UX verified |
| 15 — End-to-end evaluation | Representative RAG dataset, retrieval ablations, groundedness/citation checks, agent scenarios, security and local performance, README/demo | Flagship real Gmail workflow passes; evaluation results and limitations recorded; no critical defects or authorization leakage |

Stages are sequential by default. Introduce schema, security, jobs, UI and tests when first needed; later stages harden or polish existing components rather than postpone essential correctness. Do not enable real external writes before Stage 12 safety gates are implemented. Stage 11 may use proposal persistence and fake action outcomes without dispatch. Stage 09 can test Gmail REST directly before Stage 10 routes production mailbox reads through MCP.

## Product milestones
- Stage 03: secure single-company, multi-employee application.
- Stage 05: indexed PDF knowledge base.
- Stage 07: standalone grounded RAG.
- Stage 08: persistent conversational knowledge assistant.
- Stage 10: real Gmail mailbox through custom MCP.
- Stage 11: agent combining knowledge and mail with reviewable proposals.
- Stage 12: approved real external actions.
- Stage 15: complete evaluated R1.

## Stage 01 proposed task breakdown
Finalize exact boundaries before execution; subsequent stages are decomposed only when reached.

| Task | Scope |
|---|---|
| 01.01 | Initialize monorepo, documentation placement, Git ignore and environment example |
| 01.02 | Backend skeleton, Python 3.12, uv, FastAPI, module boundaries and basic tests |
| 01.03 | React/TypeScript/Vite skeleton, theme tokens and frontend tooling |
| 01.04 | Local Docker Compose service definitions and development startup |
| 01.05 | Configuration, structured logging, request correlation and health endpoints |
| 01.06 | Foundation smoke tests, startup documentation and developer review |

Stage 01 health checks must reflect only configured dependencies; full database readiness is verified in Stage 02. Do not implement business modules in the foundation tasks.

## Task file convention
Create `tasks/stage-XX/TASK-XX.YY.md` incrementally. Each task includes:

```markdown
# TASK-XX.YY — Title
## Objective
## Prerequisites
## Reference documents
## Implementation scope
## Functional requirements
## Technical constraints
## Out of scope
## Automated tests
## Acceptance criteria
## Manual verification
## Expected deliverables
## Completion instructions
Follow AGENTS.md. Stop after this task and wait for developer approval.
```

## Execution and review workflow
1. Developer and assistant agree on task scope and acceptance criteria.
2. Codex reads AGENTS.md, the task and relevant design documents; inspects existing code.
3. Codex implements only scoped changes and relevant tests.
4. Codex runs verification and reports actual results, including skipped tests and blockers.
5. Developer reviews changed files, execution flow, SQL, architecture decisions and failure handling.
6. Developer manually tests using commands, expected outputs, database queries, logs or browser workflows as applicable.
7. Resolve defects; developer explicitly approves and commits the changes.
8. Proceed only after approval. No automatic next task, commit or push.

## Completion gates
- All scoped requirements and acceptance criteria met.
- Relevant automated tests, lint/type checks and security checks pass.
- Flyway migrations and database constraints verified when applicable.
- Manual verification completed by developer; code and execution flow understood.
- No unresolved critical defects; limitations and unexecuted checks disclosed.
- Documentation updated for approved changes; developer approves and commits.

## Constraints and deferred work
- Free/open-source development stack; local Ollama inference, optional explicitly enabled OpenAI adapter later. No automatic paid fallback.
- Flyway exclusively owns schema DDL, including checkpoint schema; SQLAlchemy is for persistence.
- Custom RAG, LangGraph orchestration, custom Gmail MCP; no full mailbox replication.
- Human approval for every external write; deterministic action execution; no blind retry of uncertain writes.
- Single tenant with multiple employees, tenant-aware design for future expansion.
- Local-first; AWS, CI/CD and cloud infrastructure deferred until product completion.
- Testing strategy refined per stage; real Gmail/model tests opt-in, deterministic tests use fakes, database tests use real PostgreSQL.
- Model quality, local latency, SDK compatibility and OAuth behavior are unverified until tested. Record measured results, not promises.
- No fixed task count or timeline beyond the approved sequence. Resolve outstanding database/API refinements before affected migrations.

## Current status
All 15 implementation stages are pending. Next: agree Stage 01 task files, beginning with TASK-01.01. No implementation or tests have been performed by this plan.
