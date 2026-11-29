# TASK-02.08 — Security functions, RLS and grants

## Objective
Implement database-level authorization according to AGENTS.md and the canonical DATABASE.md, HLD.md and LLD.md. Complete V012–V014 without changing applied migrations.

## Scope
- V012__security_functions.sql: transaction-local tenant/user context helpers, active identity checks and narrowly scoped pre-authentication functions as documented. Missing, invalid or inactive context must fail closed. Avoid recursive RLS. Harden SECURITY DEFINER functions with trusted search_path, qualified names, minimal ownership privileges and explicit EXECUTE grants; revoke PUBLIC execution.
- V013__row_level_security.sql: enable and force RLS on applicable business tables according to the documented access matrix. Enforce tenant boundaries, employee ownership, company/private knowledge visibility, active-version retrieval and authorized ingestion paths. Cover both USING and WITH CHECK where applicable. Admin role in the application must not imply access to private employee documents, mail, conversations or actions. Child-table access must respect parent authorization. Do not expose secrets or checkpoints through generic user access.
- V014__grants.sql: explicit least-privilege schema/table/column/function privileges for app, worker and maintenance logins according to DATABASE.md. Preserve migrator-only DDL, restricted checkpoint access and append-only runtime audit access. No superuser, BYPASSRLS, unrestricted role switching or broad PUBLIC privileges. Keep cross-tenant background operations narrowly scoped; do not invent a privileged bypass to make tests pass.
- Review existing constraints and role provisioning. If a documented policy cannot be implemented safely with existing roles or schema, stop and request a decision before applying migrations. Do not silently change architecture. Do not switch backend readiness credentials or implement SQLAlchemy transaction management yet (TASK-02.09).

## Verification
Add rollback-only security SQL tests and any necessary multi-session/real-login probes. Use real runtime logins, not only administrator sessions. Seed two tenants, multiple employees and admins, company/private documents and representative child records in disposable PostgreSQL. Verify positive authorized access and negative cross-tenant, cross-user and admin-private access; SELECT, INSERT, UPDATE and DELETE as relevant; ownership spoofing; missing/invalid context; inactive users/tenants; transaction-local context reset after commit and rollback; restricted credentials/checkpoints; audit mutation denial; pre-auth function output and grants; no recursive policy failures; no DDL or role escalation. Test both retrieval branches and relevant child-table access. Verify worker/maintenance operations against the documented matrix, including global jobs where applicable. Explicitly document the trust boundary: custom GUCs are set by trusted application code, not independent authentication against arbitrary SQL execution.

Run fresh disposable Flyway migrate/validate/info/repeat migrate and all prior SQL suites, adapting test harnesses where necessary without weakening assertions. Verify catalog RLS/FORCE flags, policy definitions, role attributes and effective privileges. Run existing backend tests, Ruff, mypy, Compose validation and git diff --check. Verify readiness. Request explicit approval before applying V012–V014 to the existing local volume. Preserve all existing data and checkpoint bookkeeping. No destructive reset.

## Manual verification and expected behavior
Update README with exact PowerShell commands for the new security probes and DBeaver steps using actual role logins. Include:
1. Flyway info/validate/migrate: V001–V014 successful; repeat migrate no-op.
2. Catalog query for RLS and FORCE RLS on applicable tables: flags match documented matrix.
3. Catalog queries for policies and role grants: only intended privileges, no runtime BYPASSRLS or superuser.
4. Run security probes: exit 0; fixtures rolled back or disposable database removed; positive access succeeds, unauthorized access returns no rows or permission/constraint error as appropriate.
5. As contextops_app without trusted context: protected business data inaccessible; no credential/checkpoint exposure or unauthorized audit mutation.
6. Existing local table counts and checkpoint bookkeeping unchanged; readiness HTTP 200.

Report actual test results, security decisions, deferred items and limitations. Stop at READY_FOR_REVIEW. Do not commit, push or start another task.
