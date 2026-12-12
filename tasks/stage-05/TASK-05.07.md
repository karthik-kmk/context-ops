# TASK-05.07 — Final ingestion verification

## Objective
Complete Stage 05 automated acceptance without expanding product scope. Follow AGENTS.md and canonical architecture, database and API documents. Reuse existing harnesses and tests; add only meaningful missing coverage.

## Verification
- Run fresh Flyway through V019 and supported upgrade verification from V018 (or existing V014 fixture), preserving data; verify restricted roles and RLS. Do not edit applied migrations.
- Run full Linux backend regression, dedicated delivery/activation tests, offline parser/tokenizer/embedding suites, frontend tests/lint/typecheck/build, Ruff, mypy, lock validation, Compose validation and git whitespace checks. Account for every skip via dedicated runs or explicit limitations.
- Exercise real upload-to-READY with pinned offline models and private storage. Verify contiguous chunk positions, finite normalized 384-dimensional vectors, source metadata, complete staging, and atomic activation/job success. Check failed reindex preserves previous READY version; verify cross-tenant/private isolation and deleted/staged versions remain inaccessible to application reads.
- Verify duplicate delivery, broker message loss, worker termination/recovery, readiness advertisement expiry, lease renewal during slow parsing/inference, stale fencing, retry exhaustion, and delete/retry/reindex races. Prefer deterministic fault injection and bounded disposable real-process probes. Verify no stale attempt can persist or activate; no transaction spans parsing or inference. Reuse coverage where already sufficient.
- Verify production worker image build from locked dependencies using a clean build where feasible; distinguish clean image build from cold dependency-cache build. Verify explicit checksum-validated read-only model mounts, missing-artifact startup failure, offline inference, restricted credentials, queue subscription and clean shutdown. Do not download unapproved artifacts or add dependencies. Record resource measurements and distinguish samples from peak measurements. If cold-cache verification is impractical, report why rather than claiming success.
- Use isolated disposable infrastructure; never mutate persistent data/storage. Clean up only resources created for verification, including on failure; preserve approved model/wheel caches. No development servers or persistent background services. Temporary disposable test services only as permitted by AGENTS.md.
- Confirm LLD default embedding batch size 8 and README runbook match implementation. Fix material defects within scope; report blockers requiring approval. Physical orphan cleanup and retrieval implementation remain deferred.

## Manual verification (deferred)
Document exact existing runbook commands for local model provisioning, migration validation, worker/dispatcher startup and upload via Swagger/UI. Expected: HTTP 202, PENDING/PROCESSING then READY, successful job and complete chunks; reindex retains old active version until success; invalid PDF fails safely; deletion hides immediately; unauthorized private access denied. Do not perform persistent-stack or browser checks now.

## Completion
Report actual commands, results, test counts/skips, any new tests or fixes, resource usage, cleanup, limitations and manual checks deferred. Stop at READY_FOR_REVIEW or BLOCKED. Do not commit, push or begin Stage 06.
