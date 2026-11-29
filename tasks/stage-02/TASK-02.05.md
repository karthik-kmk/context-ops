# TASK-02.05 — Integrations and action approval tables

## Objective
Implement V005 and V006 according to AGENTS.md and the canonical DATABASE.md, LLD.md and API_CONTRACTS.md. Inspect existing migrations and verification conventions first. Do not modify applied migrations.

## Scope
- V005__integrations.sql: connections, credentials, oauth_states, mcp_execution_grants.
- V006__actions.sql: actions, action_versions, action_approvals, action_attempts.
- Enforce tenant/user/connection ownership with composite keys, documented status checks, uniqueness, immutable version references, approval binding to exact version/hash, and attempt uniqueness as specified. Defer circular or unavailable cross-module foreign keys to V010 and secondary indexes to V011; retain integrity-critical unique indexes now.
- Store encrypted credential fields and hashes using documented types; never insert real credentials or plaintext tokens in fixtures. No OAuth, encryption implementation, MCP calls, action dispatch, ORM, RLS or frontend work.
- Resolve discrepancies between canonical docs explicitly with developer approval before applying migrations (including grant claims, action-version citations and retention/redaction requirements). Do not invent missing fields silently. Record deferred decisions in existing documentation.
- Add rollback-only SQL verification following existing tests/integration conventions. Cover valid fixtures, cross-tenant/user/connection/version references, duplicate provider connections and grant identifiers, invalid statuses, approval/version mismatches where database-enforceable, and active-attempt uniqueness. Identify application-only invariants separately. Verify runtime roles still lack table access.
- Verify on disposable PostgreSQL with the pinned Community Flyway image before requesting approval to migrate the existing local volume. Preserve credentials and volumes. Run previous SQL suites, Flyway validation and repeat migration, backend Linux tests/lint/format/mypy, Compose validation and git diff --check. Keep secrets out of logs.
- Update README with exact verification commands. Report actual results, limitations and deferred constraints. Stop for developer acceptance; no commit, push or next task.

## Manual verification and expected behaviour
From repository root, after approved local migration:

```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
docker compose run --rm flyway migrate
curl.exe -i http://127.0.0.1:8000/health/ready
```
Expect V001–V006 successful, validation success, repeat migrate no-op and readiness HTTP 200. Run the new SQL suites using the exact README commands; expect success and rollback with no persistent fixtures.

In DBeaver as contextops_admin (127.0.0.1:5433):

```sql
SELECT table_schema, table_name FROM information_schema.tables
WHERE table_schema IN ('integrations','actions') AND table_type = 'BASE TABLE'
ORDER BY table_schema, table_name;
SELECT count(*) FROM integrations.connections;
SELECT count(*) FROM integrations.credentials;
SELECT count(*) FROM integrations.oauth_states;
SELECT count(*) FROM integrations.mcp_execution_grants;
SELECT count(*) FROM actions.actions;
SELECT count(*) FROM actions.action_versions;
SELECT count(*) FROM actions.action_approvals;
SELECT count(*) FROM actions.action_attempts;
```
Expect four tables in each schema and all counts zero. As contextops_app, run separately:

```sql
SELECT * FROM integrations.credentials;
SELECT * FROM actions.actions;
```
Expect permission denied for both. Runtime grants remain deferred to V014. Review staged diff and confirm .env remains ignored before developer acceptance.
