# TASK-02.02 — Extensions, schemas and identity tables

## Objective
Implement the first two versioned Flyway migrations according to AGENTS.md and docs/DATABASE.md. Stage 02.01 is accepted. Preserve the existing local database and credentials.

## Scope
- Inspect existing provisioning, Flyway configuration and canonical database design before editing.
- Create `database/migrations/V001__extensions_and_schemas.sql` and `V002__identity.sql` (use canonical filenames if specified by DATABASE.md).
- V001: enable pgvector and other explicitly required extensions; create the documented application schemas with migrator ownership. Keep Flyway history separate and public restricted. Verify extension creation works with the restricted migrator; if an extension requires bootstrap privileges, use narrowly scoped idempotent bootstrap installation with explicit approval before applying to the existing database, and document the exception. Never elevate the migrator to superuser.
- V002: implement identity.tenants, identity.users and identity.sessions exactly as documented, including UUID keys, tenant-aware relationships, required timestamps, status/role checks, password hash and session hash storage, uniqueness and intrinsic constraints. No plaintext passwords or session tokens. Defer cross-module constraints and secondary indexes to their designated migrations; do not duplicate them later.
- Do not seed real users or tenants. Bootstrap admin application CLI belongs to Stage 03. Do not add RLS, security functions, runtime business grants, ORM mappings or auth endpoints yet. Preserve runtime denial of DDL and avoid premature access to identity data.
- If the canonical design is ambiguous or conflicts with PostgreSQL behavior, report the issue rather than silently inventing a schema contract.

## Verification
- Validate Compose configuration and run Flyway info, migrate, validate, then migrate again. Verify V001 and V002 are successful and the second migrate is a no-op. Obtain approval before applying changes to the existing persistent database if required by AGENTS.md.
- Verify fresh initialization using the final Community image on an isolated disposable PostgreSQL database/instance with equivalent provisioning. Do not reset the development volume. If unavailable, report the gap.
- Verify extension availability and installed version, schema ownership, identity columns and constraints against DATABASE.md. Use rollback-only SQL probes with synthetic fixtures for valid inserts, duplicate identities, invalid role/status, invalid tenant references and cross-tenant session ownership where defined. Verify runtime roles cannot create schemas or read identity tables before grants. Do not print credentials or hashes.
- Run existing backend Linux pytest, Ruff and mypy checks; confirm readiness remains 200 and git diff --check passes. Verify .env remains ignored.
- Update README only where setup or verification changes. Report actual commands/results, migration ownership, deviations and blockers. Never modify an applied migration to fix a later issue. Stop after this task; no commit or push.

## Manual verification and expected behavior
From repository root (PowerShell):

```powershell
docker compose run --rm db-provision
docker compose run --rm flyway info
docker compose run --rm flyway migrate
docker compose run --rm flyway validate
docker compose run --rm flyway migrate
curl.exe -i http://127.0.0.1:8000/health/ready
```
Expected: all commands succeed; V001 and V002 applied successfully; repeat migration reports up to date; readiness HTTP 200.

Connect in DBeaver as contextops_admin at 127.0.0.1:5433, database contextops, using existing local credentials. Refresh the schema tree and execute:

```sql
SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';
SELECT schema_name, schema_owner FROM information_schema.schemata
WHERE schema_name IN ('identity','knowledge','agent','integrations','actions','infra','audit','checkpoints');
SELECT table_name FROM information_schema.tables WHERE table_schema = 'identity' ORDER BY table_name;
SELECT version, description, success FROM flyway_history.flyway_schema_history WHERE version IS NOT NULL ORDER BY installed_rank;
SELECT count(*) FROM identity.tenants;
SELECT count(*) FROM identity.users;
SELECT count(*) FROM identity.sessions;
```
Expected: vector installed; eight application schemas owned by migrator; identity tables sessions, tenants, users; two successful versioned migrations; all three tables empty in the development database. Inspect columns and constraints against DATABASE.md. As contextops_app, `SELECT * FROM identity.users;` and `CREATE SCHEMA permission_probe;` must fail (run separately). Report any discrepancy before acceptance.
