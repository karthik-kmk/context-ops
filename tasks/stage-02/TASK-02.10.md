# TASK-02.10 — Database integration tests and stage verification

## Objective
Close Stage 02 with reproducible verification of the database foundation. Follow AGENTS.md and the canonical DATABASE.md, LLD.md and IMPLEMENTATION_PLAN.md. Inspect existing tests and harnesses before adding anything; reuse them rather than duplicating coverage.

## Scope
- Provide a documented, reproducible aggregate verification command for a disposable PostgreSQL instance using the existing pinned images and Flyway configuration. Run bootstrap, V001–V014, validate, info and repeat migrate (no-op). Never reset the existing local volume.
- Run all eight existing rollback-only SQL suites, real-login security harness, agent concurrency probe, pinned checkpoint saver compatibility probe, and SQLAlchemy integration tests. Reuse existing scripts; document prerequisites and any separate commands needed. Fail on errors and clean up disposable resources.
- Extend the two-session agent concurrency test: first transaction inserts an active execution; competing transaction attempts another active execution in the same conversation; establish that it waits, then commit the first transaction and assert the competitor fails with SQLSTATE 23505 for the intended partial unique index. Use bounded synchronization/timeouts, not timing alone. Retain the existing rollback/retry scenario. Use disposable fixtures and clean up committed test data. Verify a terminal execution permits a subsequent execution.
- Verify real runtime logins, fail-closed missing/invalid context, cross-tenant and cross-user isolation, admin-private isolation, both retrieval branches, worker staging boundaries, audit mutation denial, privilege escalation denial, and pooled context reset after commit, exception and cancellation. Reuse existing coverage and fill material gaps within Stage 02 only. Do not claim worker retrieval application filtering is implemented yet.
- Verify runtime backend uses contextops_app, not bootstrap/migrator credentials; check readiness/liveness and disposable database outage/recovery. Verify schema ownership, forced RLS, checkpoint bookkeeping, and existing local Flyway validation without modifying local data. Check migration startup gate against canonical design; if missing or ambiguous, report and request approval before changing orchestration.
- Run backend pytest (including real database tests), Ruff lint/format, mypy, uv lock --check, Compose validation, and git diff --check. Report actual counts, skips, warnings and failures. Verify secrets and generated artifacts remain untracked; do not print credentials.
- Update README with concise verification commands and expected outcomes. Record outstanding limitations in existing appropriate documentation only; no new progress document.

## Boundaries
No new business repositories, authentication, Celery, Gmail, MCP, LangGraph runtime or frontend implementation. No new major dependencies without approval. Do not edit applied migrations; if a defect needs a schema fix, report it and seek approval for a forward migration. Do not broaden grants to make tests pass. Deferred dispatcher/MCP/checkpointer roles, async saver runtime compatibility, Gmail context, action citations/redaction and retention/recovery logic remain deferred unless already required by canonical Stage 02 acceptance. Do not claim ORM mapping drift coverage for mappings that do not yet exist. No production or paid services. Do not commit, push, or start Stage 03.

## Acceptance criteria
- Clean disposable bootstrap and all migrations succeed; repeat migration is a no-op.
- All existing SQL/security/checkpoint/transaction suites pass; both concurrent rollback and commit-conflict scenarios pass.
- Runtime isolation and restricted credentials verified; no unexpected privilege grants or local data changes.
- Existing backend regressions and static checks pass; health recovers after disposable outage.
- Reproducible verification instructions and explicit deferred items are documented. Any failed or unexecuted check is reported, not marked passed.

## Manual verification (provide exact PowerShell commands in README and final report)
1. Run the aggregate disposable verification command(s). Expected: exit 0, all suites pass, disposable resources cleaned up; concurrent commit conflict returns 23505 and rollback scenario permits retry.
2. Run local Flyway info, validate and migrate. Expected: V001–V014 successful, no pending migrations, repeat migrate no-op (unless an explicitly approved forward migration was necessary).
3. In DBeaver as contextops_admin, inspect application schema table counts, forced RLS and checkpoint bookkeeping. Expected: existing data unchanged, 25 forced-RLS tables, 77 policies and checkpoint versions 0–9 unless an approved fix changes the baseline.
4. Inspect pg_stat_activity and backend configuration without exposing secrets. Expected: backend connections use contextops_app; no bootstrap/migrator credentials in backend container.
5. As contextops_app without context, query knowledge.documents and agent.conversations. Expected: zero rows; checkpoint access and restricted operations denied.
6. Check /health/live and /health/ready. Expected: HTTP 200 with PostgreSQL and Valkey up. Outage testing is disposable only.
7. Review git status and diff. Expected: only intended changes, no secrets or generated artifacts, no edits to applied migrations.

Stop after reporting implementation, files, actual verification results, manual steps and expected behavior, limitations and READY_FOR_REVIEW (or BLOCKED if appropriate). Await explicit acceptance. No commit or push.
