# TASK-05.02 — Transactional outbox and durable job claiming

## Objective
Implement reliable ingestion job delivery and ownership on the Stage 05.01 worker foundation. Follow AGENTS.md and canonical BRD/HLD/LLD/DATABASE/API documents; inspect existing schemas, grants and lifecycle code before editing.

## Implementation
- Implement application ports and PostgreSQL adapters for outbox claiming, publication acknowledgement, job claiming, heartbeat, completion and retry/recovery transitions. Reuse existing UoW and restricted roles. Use forward-only Flyway migrations only where necessary; never widen access unnecessarily.
- Claim eligible outbox rows in bounded batches using FOR UPDATE SKIP LOCKED, persist lease/claim identity, commit before broker publication. Publish only the versioned job reference (schema_version, job_id) to the ingestion queue. Fence acknowledgement by claim identity. Recover expired claims and tolerate duplicate delivery after publish/ack crash. Use documented polling/batch/lease settings (250ms/50/30s unless existing contracts differ).
- Implement atomic job claim with generation/attempt fencing, lease (60s), heartbeat (15s), and recovery scan (30s), following existing schema and lifecycle lock ordering. Resolve tenant/user context through narrowly authorized lookup, not untrusted broker arguments. Revalidate document/version eligibility and cancellation. Stale owners cannot heartbeat, complete, retry or mutate newer claims. Preserve existing active READY version and delete/reindex semantics.
- Persist bounded retry scheduling and sanitized failure classification in PostgreSQL; use exponential backoff with jitter for safe transient failures. Do not use Celery autoretry or result backend. Ensure retry/recovery scheduling and outbox creation are atomic. Recover eligible jobs whose broker messages were lost even if outbox publication was acknowledged; throttle republication and avoid unbounded event growth. Respect terminal/cancelled jobs and attempt limits. Document crash windows and at-least-once semantics, not exactly-once claims.
- Add opt-in dispatcher Compose entry point with restricted credentials, startup after Flyway and broker readiness, clean shutdown and structured correlation logs without secrets. No network calls while holding DB transactions. Keep process-local runtime and existing queue configuration.
- Provide test-only synthetic execution to exercise the lifecycle. Do not mark real ingestion jobs successful or consume them with a placeholder handler; keep real dispatch/consumption safely gated until TASK-05.06 supplies the handler. No PDF parsing, embedding, activation or physical cleanup implementation here.

## Automated acceptance
Reuse existing disposable harness; add focused tests for concurrent dispatchers and duplicate deliveries, publish failure, publish-before-ack crash, expired claims, stale heartbeat/completion, retry exhaustion, broker message loss, cancellation/delete races, unauthorized cross-tenant access, transaction rollback and clean shutdown. Verify real PostgreSQL and Valkey behavior with synthetic jobs, not only mocks. Run full backend regression, Ruff, formatting, Linux mypy, lockfile, Compose and migration/security checks as applicable. Preserve persistent data and remove disposable resources. No new dependencies without approval.

## Manual verification (deferred)
Document exact disposable harness commands and expected results in README: concurrent dispatchers claim disjoint batches; duplicate deliveries produce one valid owner; expired leases recover with new fence; stale owner rejected; broker loss eventually republishes eligible work; cancelled jobs remain cancelled; retry exhaustion reaches terminal failure. Confirm restricted credentials and clean shutdown. Do not start persistent development services; manual checks are deferred until final project review.

## Stop condition
Report files, execution flow, migration/security changes, actual tests and skips, limitations and any deferred checks. Stop at READY_FOR_REVIEW or BLOCKED. Do not commit, push or start the next task.
