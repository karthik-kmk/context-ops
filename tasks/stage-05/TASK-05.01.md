# TASK-05.01 — Celery and worker infrastructure

## Objective
Establish the background execution infrastructure for Stage 05. Follow AGENTS.md and the existing HLD, LLD, database and API contracts. Inspect existing infrastructure before making changes; report contract conflicts rather than silently changing design.

## Implementation
- Add Celery with Valkey-compatible Redis transport. Verify exact compatible versions, licenses and Python 3.12 support; follow dependency approval rules before adding dependencies. Update the lockfile only for approved dependencies.
- Configure typed worker settings and a Celery application in the infrastructure/bootstrap layer, keeping domain and application code independent of Celery. Use JSON-only serialization, late acknowledgments, reject on worker loss, prefetch 1, ignored results, no result backend, broker startup retry and 3600-second visibility timeout. Do not introduce automatic business-task retries.
- Configure explicit ingestion, interactive, actions and maintenance queue routing; only enable the ingestion worker service now, with concurrency 1. Reserve other queues for later stages. Broker messages must contain only the versioned job reference, not document content, credentials or user data.
- Add a worker entry point and Compose service using the existing backend image/codebase, restricted worker database credentials, private document volume and non-root runtime. Respect migration startup gating. Do not expose broker or worker ports unnecessarily. Preserve existing API readiness semantics and local data.
- Establish process-local async runtime lifecycle for future use cases: initialize after worker process creation, reuse the process-local event loop and restricted database resources, close them on shutdown. No inherited connection pools, per-task loop churn or external work inside database transactions. Use existing UoW conventions.
- Add a harmless test-only task/probe to verify serialization, routing and execution. Do not consume real pending ingestion jobs or register a production no-op ingestion handler. No outbox dispatch, durable claim/retry implementation, parsing, embedding, schema changes or frontend changes in this task.
- Document worker configuration, startup/shutdown and verification commands concisely in existing docs.

## Automated acceptance
- Test settings, serialization, queue routing, worker resource lifecycle and invalid configuration. Verify restricted worker role and absence of migrator credentials in worker runtime configuration.
- Where permitted by AGENTS.md, verify broker-to-worker execution in isolated disposable infrastructure with synthetic data, then remove all temporary resources. If approval is required, request it or report the unexecuted check; do not start persistent services or development servers.
- Run existing backend regression suite, lint, formatting, mypy, lockfile validation, Compose configuration validation and git diff --check. Report actual results and any skipped checks. Do not mutate persistent data or consume existing pending jobs.

## Deferred manual verification
For final project review, start the worker using the documented Compose command. Expected: worker connects to Valkey, subscribes only to ingestion, uses restricted credentials, shuts down cleanly, and leaves existing pending jobs untouched until the dispatcher and ingestion handler are implemented. Verify the disposable probe using the documented test command; expected: one successful synthetic task execution without a result backend. Stop the worker afterward.

## Completion
Report changed files, execution flow, dependency versions/licenses, configuration decisions, test results, limitations and READY_FOR_REVIEW status. Stop after this task. No automatic commit, push or next task.
