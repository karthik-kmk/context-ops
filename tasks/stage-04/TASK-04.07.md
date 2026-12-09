# TASK-04.07 — Final Stage 04 verification

## Objective
Close Stage 04 with automated regression and security verification. Follow AGENTS.md and the canonical design documents. Review the existing tests before adding coverage; do not duplicate adequate tests.

## Tasks
1. Run the full disposable backend stage verification, including upgrade from V014 through V018, fresh migration/security probes, restricted-role checks and readiness recovery. Confirm cleanup. Run backend lint, formatting, type checking and lockfile validation.
2. Verify existing coverage for document visibility and private ownership (including administrators), cross-tenant and inactive identities, deleted documents, metadata-only access, download authorization, CSRF/origin and upload limits. Verify raw version and chunk restrictions remain intact.
3. Verify upload/retry/reindex idempotency, concurrent lifecycle operations, transactional job/outbox/audit creation, rollback and source cleanup, cancellation, and preservation of active READY versions during reindex. Check storage path safety and bounded PDF validation. Add focused regression tests only where meaningful gaps exist. Do not implement ingestion workers or orphan reconciliation here.
4. Run full frontend tests, lint, typecheck and production build. Verify all eight document endpoint mappings, account switching, stale responses, polling cleanup, mutation retry keys, download safety and absence of fixture code or secrets in production output. Use existing isolated test mechanisms without starting development servers.
5. Check documentation consistency, Compose configuration and Git whitespace/status. Report actual commands, counts, failures, skipped checks and remaining limitations. Check persistent Flyway status without modifying persistent data; distinguish pending migrations from validation errors. Do not expose credentials.

## Constraints
No new features, unrelated refactors, dependencies or migrations without approval. Preserve applied migrations and persistent database/storage. Disposable test infrastructure is allowed under AGENTS.md; clean it up. Do not start development servers or leave background processes running. Do not commit, push or start Stage 05. Stop with READY_FOR_REVIEW or BLOCKED and a concise report.

## Operator verification (deferred to final project review)
- Apply pending migrations through V018 and validate; expect successful migration history and healthy backend.
- Review all eight document endpoints in Swagger and the Knowledge Library in the real browser for admin and employee roles. Expect company/private authorization, correct upload/replay, filters, download, history and immediate logical deletion. Use disposable READY/FAILED fixtures for retry/reindex; do not fabricate ingestion states in persistent data.
- Verify database receipts, jobs, outbox, audit and source files; expect no duplicates or leaked files from handled failures. Actual ingestion, physical cleanup and crash/orphan reconciliation are later-stage work.
- Manual verification is explicitly deferred, not passed. Report any remaining automated coverage gaps before stage acceptance.
