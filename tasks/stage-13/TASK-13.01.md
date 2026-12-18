# TASK-13.01 — Recovery, cleanup and retention

Follow AGENTS.md and canonical BRD/HLD/LLD/DATABASE/API contracts. Implement only missing reliability and retention functionality; reuse existing worker, dispatcher, lease and recovery mechanisms. Do not rewrite working components.

## Scope
- Inspect existing recovery paths for ingestion, knowledge/agent execution, action dispatch and reconciliation. Close only material gaps in fenced lease recovery, lost broker delivery and bounded retries. Never resend an uncertain external write; preserve unresolved attempts and evidence.
- Implement deferred physical document/source/chunk and orphan storage cleanup through existing storage port and maintenance jobs. Respect active versions, staged attempts, citations, logical deletion, ownership and concurrent uploads; use safe bounded batches, grace periods, idempotent deletion and retry. Never delete a live reference or follow arbitrary paths/symlinks. Do not hold database transactions during external storage operations; coordinate cleanup with writers using durable claims/fences.
- Implement missing retention cleanup per canonical design: terminal execution events (7 days), terminal checkpoints (24 hours), terminal transient Valkey data (15 minutes), action payloads (30 days), action metadata/audit (90 days), revoked/expired sessions and OAuth state as specified. Preserve active or awaiting-approval executions, unresolved/uncertain actions, required references and audit integrity. Retain minimum replay protection until grants cannot be accepted. Use existing restricted roles and narrowly scoped maintenance interfaces; do not broaden access to private data. If a retention rule conflicts with existing constraints or documented semantics, report the conflict rather than deleting unsafe data.
- Wire bounded periodic maintenance into existing infrastructure, with duplicate-safe execution and sanitized operational logs. No new scheduler/dependency unless approved. Keep ACTIONS_ENABLED=false by default. No live Gmail calls.
- Any new migration, dependency or privilege expansion requires explicit approval before implementation. Never modify applied migrations.

## Verification
Run one focused maintenance/recovery test group covering new behavior, including active-reference protection, duplicate cleanup, owner isolation, and uncertain-action preservation. If migration required, verify restricted roles and fresh/upgrade behavior using existing harness. Run focused Ruff/mypy and git diff --check. Reuse prior successful verification; no full regression, repeated unrelated tests, benchmarks or live provider/model calls. Disposable resources only; clean up afterward. Do not start development servers.

## Manual verification (deferred to Stage 15)
With controlled fixtures, logically delete a document, run maintenance, confirm eligible physical data removed and live data untouched. Confirm expired terminal artifacts are cleaned while active/awaiting approval and uncertain actions remain intact. Simulate stale delivery and verify no duplicate external write.

## Stop
Report changed files, actual focused test results, migration/dependency changes, remaining gaps and expected manual behavior in 15–20 lines. Stop at READY_FOR_REVIEW or BLOCKED. Do not commit, push or advance tasks.
