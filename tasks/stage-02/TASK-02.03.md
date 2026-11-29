# TASK-02.03 — Knowledge and vector storage tables

## Objective
Implement V003 knowledge schema migration following AGENTS.md and docs/DATABASE.md. V001 and V002 are already applied and immutable.

## Scope
- Create `database/migrations/V003__knowledge.sql` for `knowledge.documents`, `knowledge.document_versions`, and `knowledge.document_chunks`.
- Follow canonical column definitions, ownership, statuses, UUID keys, UTC timestamps, visibility and lifecycle constraints in DATABASE.md. Preserve tenant-scoped composite references to identity and between knowledge tables. Ensure document/version/chunk relationships cannot cross tenants or documents.
- Support immutable source versions, staged chunks, active version pointer, soft deletion, and atomic future version activation. Defer circular/cross-module constraints to V010 where the design specifies; do not silently omit them or change the design.
- Use pgvector VECTOR(384) and the documented weighted English TSVECTOR (heading A, content B). Explicitly qualify extension objects or use a safe migration search path. Follow documented chunk position, page references and uniqueness constraints.
- Defer secondary indexes (including GIN) to V011, RLS and grants to their designated migrations. No HNSW, ingestion, embedding generation, SQLAlchemy, API or frontend work.
- Add rollback-only integration SQL fixtures under tests/integration and document exact commands in README. Test valid inserts, invalid dimensions, invalid statuses/visibility, duplicate chunk positions, cross-tenant and cross-document references, and generated search vectors. Identify constraints intentionally deferred to V010. Keep runtime roles denied access until grants are introduced.

## Verification
Apply V003 through Flyway on the existing local database; never reset volumes, modify applied migrations, or elevate runtime roles. Validate and rerun migrate (no-op). Verify fresh migration chain on an isolated disposable PostgreSQL instance. Run existing identity SQL checks and backend Linux pytest, Ruff and mypy. Report actual results and any design ambiguities; stop for approval if a material schema decision is required. Do not commit, push or proceed to the next task.

## Manual tests and expected behaviour
From repository root:
```powershell
docker compose run --rm flyway migrate
docker compose run --rm flyway validate
docker compose run --rm flyway info
docker compose run --rm flyway migrate
```
Expected: V001–V003 successful, validation passes, repeat migration no-op.

In DBeaver (127.0.0.1:5433, contextops, bootstrap admin):
```sql
SELECT table_name FROM information_schema.tables WHERE table_schema = 'knowledge' ORDER BY table_name;
SELECT table_name, column_name, udt_name FROM information_schema.columns WHERE table_schema = 'knowledge' AND udt_name IN ('vector', 'tsvector');
SELECT count(*) FROM knowledge.documents;
SELECT count(*) FROM knowledge.document_versions;
SELECT count(*) FROM knowledge.document_chunks;
```
Expected: three knowledge tables; vector and tsvector columns; all counts zero after rollback-only tests. Inspect vector column type in DBeaver or pg_catalog to confirm dimension 384. Run the integration SQL script using the exact README command; expect successful assertions and rollback. As contextops_app, SELECT from knowledge.documents must fail with permission denied. Readiness remains HTTP 200. Review diff and confirm no credentials or generated files are tracked.
