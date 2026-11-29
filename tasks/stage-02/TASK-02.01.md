# TASK-02.01 — Flyway infrastructure and database role provisioning

## Objective
Establish repeatable local migration execution and least-privilege database identities before introducing business schemas.

## Scope
Read AGENTS.md, DATABASE.md, HLD.md, LLD.md and IMPLEMENTATION_PLAN.md. Inspect existing Compose, settings and README. Follow canonical role names and migration conventions in the repository; do not invent conflicting names. Report any design conflict before proceeding.

- Add a pinned, PostgreSQL 17-compatible Flyway Community container as a one-shot migration service, with read-only migration mounts and explicit configuration. Verify version compatibility and licensing. Use the existing database and Compose network; keep host mapping `127.0.0.1:5433:5432` unchanged.
- Add repeatable role provisioning under `database/bootstrap/` (or canonical documented location), runnable against the existing initialized volume, not only on first PostgreSQL startup. Use the bootstrap admin solely for provisioning. Create documented migrator, application, worker and maintenance identities with distinct credentials and least privilege. Defer checkpoint/MCP-specific identities if their documented lifecycle requires later tasks. No runtime identity may be superuser, have BYPASSRLS, CREATEROLE or CREATEDB, or inherit the migrator/admin role. Restrict public schema creation and unnecessary default access; preserve required connectivity. Do not grant broad future table access; later migrations own schema-specific grants.
- Make the migrator able to create the planned schemas and own migration objects/history without superuser privileges. Keep privileged extension installation decisions for TASK-02.02; do not silently elevate the migrator.
- Use ignored local `.env` for credentials, placeholders in `.env.example`, no secrets in tracked files, command output or image layers. Provisioning must safely handle special characters and repeated runs without silently rotating existing passwords. Document explicit rotation procedure or limitation. Do not delete existing volumes or reset credentials.
- Configure Flyway with clean disabled, validation enabled, no baseline-on-migrate or out-of-order migrations. Keep the migration directory ready for V001 in TASK-02.02; do not add dummy versioned migrations or business tables. Verify empty migration behavior using the pinned Flyway version and report actual results. Document explicit provisioning, info, validate and migrate commands and exit-code behavior. No automatic migration from FastAPI startup.
- Preserve existing backend readiness behavior. Do not introduce SQLAlchemy, business schemas, RLS policies or frontend changes in this task. If readiness still uses bootstrap credentials, explicitly document the temporary exception and defer runtime credential cutover to the database foundation tasks; never use admin for business queries.

## Verification
Run Compose configuration validation, provisioning twice, Flyway info/validate/migrate against the existing local database, and existing backend regression checks. Test actual connections with each provisioned identity. Verify role attributes and effective privileges, including denied schema creation for runtime roles and allowed schema creation for migrator (use a disposable transaction rolled back). Verify no runtime role can SET ROLE to admin/migrator. Check migration history behavior and ensure no versioned migration was applied. Confirm credentials are ignored and no secrets are printed. Report actual commands/results and any limitations. Do not commit, push or begin another task.

## Manual tests and expected behaviour
Provide exact PowerShell commands in the README for the implemented service names and provisioning workflow, including safe credential setup. From repository root:
1. `docker compose config --quiet` — exit 0.
2. Run documented provisioning command twice — both succeed, existing data and credentials preserved.
3. Run documented Flyway info, validate and migrate commands — exit 0 for supported empty migration workflow; no business migration applied. If the pinned version behaves differently, explain and document the verified behavior rather than creating a dummy migration.
4. In DBeaver connect to `127.0.0.1:5433`, database `contextops`, using existing bootstrap admin credentials. Execute:
   ```sql
   SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolcanlogin
   FROM pg_roles WHERE rolname LIKE 'contextops%' ORDER BY rolname;
   ```
   Expected: documented roles present; non-admin runtime roles have all four elevated privilege flags false. Confirm role memberships and effective schema permissions using documented queries.
5. Connect as each runtime role in DBeaver using its local credentials. `SELECT current_user, current_database();` succeeds; unauthorized schema creation and role escalation fail. Use a transaction and rollback for any DDL probe.
6. `curl.exe -i http://127.0.0.1:8000/health/ready` — HTTP 200 with healthy dependencies.
7. `git diff --check` — exit 0; `.env` ignored and no real credentials tracked.

Stop at READY_FOR_REVIEW with implementation summary, engineering decisions, actual tests, manual steps and blockers.
