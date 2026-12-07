# TASK-04.01 — Document domain and PostgreSQL repositories

## Objective
Implement the document module's domain and persistence foundation using the existing knowledge schema.

## Implementation
- Read AGENTS.md and the relevant BRD, HLD, LLD, DATABASE, API_CONTRACTS and IMPLEMENTATION_PLAN sections. Inspect existing migrations and identity/database patterns before coding. Canonical contracts take precedence; report conflicts rather than guessing.
- Implement document and document-version domain entities, visibility and lifecycle statuses, and domain invariants consistent with the existing schema.
- Map existing knowledge document and version tables using SQLAlchemy. Preserve composite tenant/owner relationships and active-version references. Do not modify applied migrations or create schema through ORM.
- Define focused repository ports and PostgreSQL adapters for document creation, version creation, scoped metadata reads and listing, as required by the documented lifecycle. Reuse the existing transaction-scoped unit of work and trusted identity context; repositories must not commit independently.
- Enforce documented company/private visibility and management rules, including private ownership and tenant isolation. Exclude logically deleted documents from ordinary reads. Rely on existing RLS as defense in depth, not as a substitute for application authorization. Do not expose staged content as active knowledge.
- Keep storage, upload APIs, job orchestration, parsing, chunking, embeddings and frontend out of this task. Avoid speculative abstractions and new dependencies.
- If existing schema or grants prevent the required behavior, report the precise blocker and proposed forward-only change for approval.

## Verification
- Unit tests for domain invariants and lifecycle rules.
- Real PostgreSQL integration tests using the existing disposable harness and restricted application role: mapping, creation/read, rollback, company/private visibility, administrator inability to read another employee's private documents, cross-tenant denial, deleted-document exclusion and applicable version constraints.
- Run relevant existing regression tests, Ruff, mypy and migration validation. Report actual results and any skipped tests. Never reset the persistent local database.

## Manual verification (operator)
1. Run the documented disposable integration test command supplied in the implementation report. Expected: new document tests and existing regression tests pass; disposable resources are cleaned up.
2. Inspect the document domain, repository ports, ORM mappings and adapter transaction boundaries. Expected: schema matches Flyway, tenant context is preserved, and repositories do not commit.
3. Validate the persistent database using the existing documented Flyway validation command. Expected: validation succeeds and no existing data or applied migration is changed.
4. Review `git diff --check` and `git status --short`. Expected: no whitespace errors, secrets or unrelated changes.

No new UI or API is expected. Do not start development servers or leave background processes running. Stop after this task and report changes, test results, blockers and exact manual commands with expected results. Do not commit or push.
