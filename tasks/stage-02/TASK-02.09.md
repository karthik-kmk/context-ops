# TASK-02.09 — SQLAlchemy foundation and transaction management

## Objective
Connect the backend to the Flyway-managed PostgreSQL database through a restricted async SQLAlchemy runtime and establish reusable transaction boundaries.

## References
Follow AGENTS.md and the canonical LLD, DATABASE.md, HLD and IMPLEMENTATION_PLAN. Inspect existing configuration, health probes, Compose and V012–V014 before implementation. Resolve discrepancies with the user before changing design.

## Implementation
- Add compatible pinned SQLAlchemy 2.x dependency using uv and update the lockfile. Reuse Psycopg 3. Do not introduce Alembic or another driver.
- Implement the shared/database foundation in the existing package layout: async engine factory, async session factory, transaction/Unit of Work abstraction and lifecycle disposal. Use documented API pool size 5, overflow 5; keep configuration validated. Do not instantiate unused worker pools.
- Use explicit transaction ownership: one session per unit of work, commit on success, rollback on exception (including cancellation), close reliably. Repositories must not own commits. No global shared session, implicit external I/O inside transactions or nested transaction semantics invented for this task.
- For authenticated work, accept trusted tenant/user UUID context and bind both with parameterized PostgreSQL set_config(..., true) inside the same transaction before protected queries. Never take authorization identity directly from request headers/body. Missing or invalid context must fail closed. Provide a separately explicit unscoped transaction path for narrowly granted pre-authentication operations; do not implement authentication yet. No session-level SET or privilege escalation.
- Integrate engine lifecycle with existing FastAPI app factory/lifespan and preserve test injection. Preserve readiness semantics, bounded timeouts, sanitized errors and independent liveness. Readiness must use restricted runtime credentials; SELECT 1 does not require RLS context.
- Cut over backend runtime (including native and Compose configuration) to contextops_app. Keep bootstrap/migrator credentials confined to database tooling; do not pass them into backend containers or log connection secrets. Preserve existing local passwords and volumes. Update .env.example and README without exposing secrets. Do not change applied migrations. Ask before changing local secrets or applying any additional migration.
- Establish only shared ORM metadata/base if required by LLD; defer feature mappings/repositories to their implementation tasks. Never call metadata.create_all/drop_all. Flyway remains exclusive schema owner.
- Do not implement dispatcher, checkpointer or worker runtime wiring, identity endpoints, or new grants in this task. Document remaining role cutovers.

## Automated verification
Use real disposable PostgreSQL with Flyway V001–V014 and actual restricted logins; reuse existing security fixtures/harness where appropriate. Never seed the persistent local volume.
- Verify successful commit and exception rollback using an authorized writable fixture; cancellation cleanup and subsequent pool usability.
- Force pool size 1 / overflow 0 and demonstrate physical connection reuse (backend PID): user A transaction, user B transaction, unscoped transaction; no context leakage after commit or rollback. Include cross-tenant and same-tenant private-resource checks with nonempty fixtures. Test concurrent independent sessions separately.
- Verify missing/malformed context fails closed, and unscoped access cannot read protected rows. Verify app role cannot read forbidden password hashes, access checkpoints, mutate audit records, perform DDL or escalate roles.
- Verify backend runtime actually connects as contextops_app (current_user/session_user); check Compose runtime environment does not expose bootstrap/migrator secrets without printing secret values.
- Verify engine disposal and health behavior, including database outage and recovery, liveness independence, and sanitized errors. Preserve existing unit tests; run backend pytest, Ruff lint/format, mypy, Compose validation, Flyway validate/info and git diff --check. Report actual results and limitations.

## Manual verification (end of task)
Add exact PowerShell commands and DBeaver queries to README for the following checks, adapted to actual repo configuration:
1. Start/recreate backend with restricted credentials; expect healthy service and HTTP 200 from /health/live and /health/ready.
2. Verify actual backend database login via a safe runtime probe or pg_stat_activity; expect contextops_app, never bootstrap admin. No public diagnostic endpoint or secret output.
3. Run new transaction integration suite; expect commit, rollback, cancellation and connection-reuse isolation tests to pass with real restricted logins.
4. Connect as contextops_app in DBeaver; without context, protected SELECTs return zero rows; forbidden operations receive permission denied.
5. Stop PostgreSQL temporarily; expect readiness 503 and liveness 200; restart PostgreSQL and expect readiness 200 without backend restart. Preserve volumes.
6. Flyway validate/info; expect V001–V014 successful and no pending migrations. Confirm existing business row counts unchanged and .env ignored/untracked.

## Completion
Report files, execution flow, engineering decisions, tests, manual steps with expected results, and any blockers/deferred items. Stop at READY_FOR_REVIEW. Do not commit, push or start TASK-02.10.
