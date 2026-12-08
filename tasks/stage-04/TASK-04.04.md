# TASK-04.04 — Document lifecycle APIs

## Objective
Complete document management backend APIs using the existing domain, repositories, storage, upload transaction and V001–V017 schema. Follow AGENTS.md and canonical BRD, HLD, LLD, DATABASE and API_CONTRACTS. Inspect actual contracts before coding; stop for approval if schema, major dependencies or architectural changes are needed.

## Scope
- Implement GET /api/v1/documents, GET /documents/{id}, GET /documents/{id}/download, GET /documents/{id}/versions, DELETE /documents/{id}, POST /documents/{id}/retry and POST /documents/{id}/reindex (all under /api/v1). Use contract-defined DTOs, status codes, headers and errors.
- Stable opaque scoped pagination and documented filters; use V016 metadata projection for company version history without broadening raw version/chunk access.
- Authenticate active tenant/user, enforce mandatory password change and CSRF/origin on mutations. Company read for employees, company management for admins, private owner only even against admins. Exclude deleted and cross-tenant resources; avoid existence leaks. Revalidate authorization inside mutation transactions.
- Stream authorized original PDF from storage using contract-defined version selection; safe download headers, no filesystem paths or storage keys exposed, no long-lived DB transaction during streaming. Handle missing source safely.
- Logical deletion immediately excludes document from access/retrieval, coordinates cancellation and durable cleanup per design; no unsafe synchronous physical removal. Preserve history/foreign-key integrity and audit metadata.
- Retry eligible failed version with durable job generation; reindex creates a new version using existing source/current configuration per contract. Preserve old active READY version until successful activation in Stage 05. Resolve source reuse and cleanup ownership according to canonical design; request approval if ambiguous.
- Serialize competing lifecycle mutations; enforce one in-progress version, correct idempotency where contracted, atomic metadata/job/outbox/audit changes and rollback. Coordinate with future worker fencing protocol; document deferred worker behavior. No broker dispatch, PDF parsing, embeddings or frontend work.

## Verification
Add focused unit and real PostgreSQL integration/API tests for list filters and cursor boundaries/scope, metadata history, download bytes/headers/missing source, admin/employee/private/cross-tenant/inactive/deleted access, CSRF/origin, lifecycle eligibility and conflicts, concurrent retry/reindex/delete, rollback and durable job/outbox/audit consistency. Use controlled fixtures for READY/FAILED versions; never fake state in persistent operator database. Verify existing active READY version remains accessible during failed/pending reindex. Ensure upload regression and V016 raw-row/chunk restrictions remain intact. Run existing disposable regression harness, relevant migration/security probes, Ruff, mypy, lock and Git checks. Do not alter applied migrations or persistent data. Update affected docs and README operator walkthrough only as needed.

## Manual verification (operator)
1. Run documented disposable harness; expect all tests pass, cleanup succeeds, no persistent data changed.
2. Operator starts review environment using existing README workflow. In Swagger authenticate admin and employee separately, obtain fresh CSRF after login. List documents, filter visibility, paginate and inspect details/history. Expect company metadata visible to both; private only to owner.
3. Download authorized sample PDF; expect original bytes and safe attachment headers. Other user's private/deleted documents must be denied without metadata leakage.
4. Use disposable seeded FAILED/READY fixtures (provide exact safe setup steps in README). Retry failed version; expect contract response and one durable job/outbox. Reindex eligible READY document; expect pending new version and unchanged active pointer. Repeat conflicting operations; expect contract-defined rejection/replay without duplicates. Verify DB using read-only SQL.
5. Delete disposable sample; expect exclusion from list/details/download and durable cleanup/cancellation according to contract. Confirm employee cannot manage company documents. Clean up disposable review environment.
6. Run git diff --check and inspect git status; expect no secrets/generated PDFs or unrelated changes.

## Stop condition
Report implementation, files, execution flow, engineering decisions, migrations, actual test results, manual commands/expected results and limitations. Do not start development servers or leave background processes running; operator owns server startup. Do not commit, push or proceed to TASK-04.05. Stop for review.
