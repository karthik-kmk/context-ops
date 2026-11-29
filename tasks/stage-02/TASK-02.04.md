# TASK-02.04 — Agent, conversation and execution tables

## Objective
Implement V004__agent.sql using DATABASE.md as the authoritative schema specification and AGENTS.md as the engineering rules. Review LLD and API contracts for lifecycle and ownership requirements. Report any contradictions before applying migrations.

## Scope
- Create agent.conversations, agent.messages, agent.message_citations, agent.executions and agent.execution_events.
- Implement documented columns, UUID keys, tenant/user ownership, lifecycle checks, timestamps, nullability and uniqueness.
- Enforce same-tenant and same-conversation relationships using composite foreign keys wherever dependencies already exist. Defer circular and not-yet-available references to V010; explicitly list deferred constraints.
- Enforce one active execution per conversation with the documented partial unique index; ensure terminal executions do not block a new execution. Enforce scoped client message idempotency and execution event sequence uniqueness.
- Preserve citation provenance and documented deletion/retention semantics. Do not invent new lifecycle states or schema fields. Resolve any undocumented Gmail context or citation retention details with the developer before implementing them.
- Add rollback-only tests/integration/verify_agent_migration.sql and update README verification commands.

## Boundaries
No LangGraph runtime, checkpoints (V009), application code, SSE implementation, frontend, RLS or runtime grants. Secondary indexes belong to V011. Never edit V001–V003. Do not elevate roles, expose secrets, reset volumes or seed persistent fixtures. Use the existing Flyway and provisioning workflow. Obtain approval before applying to the existing local database; verify on an isolated disposable PostgreSQL instance first.

## Automated verification
- Fresh provisioning and V001–V004 migrate, validate, info and repeat migrate (no-op).
- Run existing identity and knowledge SQL suites plus the new agent suite. Verify valid fixtures, invalid modes/statuses, cross-tenant and cross-conversation references, duplicate client message IDs, duplicate event sequences, concurrent active execution exclusion and ability to start a new execution after terminal state. Verify citation references where enforceable now. Include a concurrent transaction probe for active execution uniqueness.
- Confirm runtime roles cannot read agent tables before grants; fixtures rolled back and local tables empty.
- Run existing Linux backend pytest, Ruff lint/format, mypy, Compose validation and git diff --check. Confirm readiness 200 and .env remains ignored.
- Report actual results, deferred constraints and blockers. Stop after this task; do not commit, push or start another task.

## Manual verification and expected behaviour
From repository root after approved local migration:
```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
docker compose run --rm flyway migrate
curl.exe -i http://127.0.0.1:8000/health/ready
```
Expected: V001–V004 successful, validation succeeds, repeat migrate no-op, readiness 200.

In DBeaver connect as contextops_admin to 127.0.0.1:5433, database contextops:
```sql
SELECT table_name FROM information_schema.tables
WHERE table_schema = 'agent' AND table_type = 'BASE TABLE'
ORDER BY table_name;
SELECT COUNT(*) FROM agent.conversations;
SELECT COUNT(*) FROM agent.messages;
SELECT COUNT(*) FROM agent.message_citations;
SELECT COUNT(*) FROM agent.executions;
SELECT COUNT(*) FROM agent.execution_events;
SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'agent';
```
Expected: five tables, all counts zero, documented active-execution partial unique index present. As contextops_app, SELECT * FROM agent.conversations; must fail with permission denied. README must include the exact command to run the rollback-only SQL suite and expected successful result.
