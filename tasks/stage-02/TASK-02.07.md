# TASK-02.07 — Cross-table constraints and indexes

## Objective
Complete the remaining database integrity constraints and query-oriented indexes using V010 and V011. Follow AGENTS.md and the current DATABASE.md; inspect V001–V009 and existing tests before implementation.

## Scope
- V010: add deferred cross-table constraints, including document active-version ownership, message-to-execution ownership, action current-version ownership and MCP grant-to-action ownership, as specified by DATABASE.md. Preserve nullable and deletion semantics. Use deferrable constraints where required for circular references; test at commit or SET CONSTRAINTS IMMEDIATE, not only rollback.
- V011: add documented secondary indexes for foreign keys, tenant/user-scoped lists and cursors, active records, job/outbox scheduling and recovery, audit and retention queries, and GIN full-text search on document chunks. Inspect existing indexes to avoid duplicates. Keep exact vector cosine search; no HNSW until justified by retrieval benchmarks.
- Preserve all applied migrations. If design and existing schema conflict, report the conflict and request approval before applying a resolution. Do not invent columns for deferred features.
- No RLS, runtime grants, ORM, application logic, new dependencies or frontend work.

## Verification
- Apply and validate V001–V011 on a disposable PostgreSQL instance using existing bootstrap and pinned Flyway. Repeat migrate must be a no-op. Run all previous SQL suites and concurrency probes.
- Add rollback-safe SQL tests for valid circular references and rejected cross-tenant, cross-document, cross-conversation and cross-action references. Explicitly force deferred constraint checks; test relevant deletion behavior. Verify index definitions, predicates, column order and GIN access method via catalogs. Do not require index scans on empty tables.
- Verify runtime roles remain restricted. Run existing Linux backend pytest, Ruff lint/format, mypy, Compose validation and git diff --check. Confirm secrets remain ignored.
- After disposable tests pass, obtain approval before applying V010–V011 to the existing local volume. Never reset or delete that volume. Verify readiness and existing data preservation.
- Record exact commands/results, limitations and any approved design clarifications in the report and concise README walkthrough. Stop for developer review; no commit, push or next task.

## Manual verification and expected behavior
From repository root (PowerShell):
```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
docker compose run --rm flyway migrate
curl.exe -i http://127.0.0.1:8000/health/ready
```
Expect V001–V011 successful, validation success, no pending migrations and HTTP 200 readiness. Run the new SQL verification suite using the exact command documented in README; expect exit 0 and no persistent fixtures.

In DBeaver, connect as contextops_admin on 127.0.0.1:5433:
```sql
SELECT conrelid::regclass AS table_name, conname, condeferrable, condeferred, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE contype = 'f' AND connamespace IN ('knowledge'::regnamespace, 'agent'::regnamespace, 'actions'::regnamespace, 'integrations'::regnamespace)
ORDER BY 1, 2;
SELECT schemaname, tablename, indexname, indexdef
FROM pg_indexes
WHERE schemaname IN ('identity','knowledge','agent','integrations','actions','infra','audit')
ORDER BY 1, 2, 3;
```
Expect the documented ownership constraints and secondary indexes, including GIN on the generated search vector. As contextops_app, SELECT from knowledge.documents must still be denied. No new business rows should remain from verification.
