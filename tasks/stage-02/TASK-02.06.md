# TASK-02.06 — Jobs, outbox, audit and checkpoints

## Objective
Implement the remaining database foundations following AGENTS.md and docs/DATABASE.md. Review existing migrations and approved design clarifications before coding.

## Scope
- V007: infra.jobs and infra.outbox_events, including durable job state, retry scheduling, leases, fencing and publication state as specified in DATABASE.md.
- V008: audit.events, with tenant ownership, metadata-only audit records and documented retention semantics. Runtime append-only grants belong to V014.
- V009: checkpoints schema objects compatible with the selected PostgreSQL LangGraph checkpointer. Verify against the exact pinned upstream package migration definitions, including migration bookkeeping and required indexes. Flyway must remain the sole schema owner; do not call checkpointer setup against application databases. If package/version or schema compatibility is unresolved, request approval before applying V009; do not invent checkpoint tables or silently defer the migration.
- Enforce documented constraints and available composite foreign keys. Leave designated circular/cross-module constraints and secondary indexes to V010/V011; security functions, RLS and runtime grants to V012–V014.
- Add rollback-only SQL verification suites and update README with exact commands. Document approved design clarifications only.

## Verification requirements
- Use disposable PostgreSQL with the same image and Flyway Community version. Provision roles, migrate V001–V009, validate, repeat migrate (no-op). Verify checkpoint schema against upstream expectations and test a minimal checkpoint round trip in the disposable environment if feasible without runtime schema creation. Report any unverified compatibility explicitly.
- Test valid job/outbox inserts, invalid states, tenant ownership, documented uniqueness/idempotency constraints, lease/retry field constraints and audit ownership. Test runtime roles remain denied access before grants. Do not claim lease fencing, delivery guarantees or append-only runtime behavior from schema tests alone.
- Rerun existing SQL suites and concurrency probe; Linux pytest, Ruff lint/format and mypy; Compose config and git diff checks.
- Obtain explicit approval before applying migrations to the existing local volume. Never reset volumes or modify applied migrations. Preserve credentials and port 5433. Verify readiness after approved migration.
- No Celery, dispatcher, LangGraph runtime, audit service, retention jobs, ORM mappings or frontend implementation. No commit/push. Stop after reporting actual results and blockers.

## Manual verification (repository root, PowerShell)
```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
docker compose run --rm flyway migrate
curl.exe -i http://127.0.0.1:8000/health/ready
```
Expected: V001–V009 successful, no pending migrations, repeat migrate no-op, readiness HTTP 200. If V009 is blocked, report it rather than marking the task complete.

In DBeaver as contextops_admin on localhost:5433:
```sql
SELECT table_schema, table_name
FROM information_schema.tables
WHERE table_schema IN ('infra', 'audit', 'checkpoints')
  AND table_type = 'BASE TABLE'
ORDER BY table_schema, table_name;
SELECT COUNT(*) FROM infra.jobs;
SELECT COUNT(*) FROM infra.outbox_events;
SELECT COUNT(*) FROM audit.events;
```
Expected: jobs, outbox_events, audit.events and the verified upstream-compatible checkpoint tables; all three business tables empty. Checkpoint migration bookkeeping may contain rows. Document exact checkpoint table names and expected bookkeeping in README.

As contextops_app, execute separately:
```sql
SELECT * FROM infra.jobs;
SELECT * FROM audit.events;
```
Expected: permission denied until runtime grants are introduced. Run the new SQL verification scripts using the exact README commands; expect success and rollback with no residual fixtures.
