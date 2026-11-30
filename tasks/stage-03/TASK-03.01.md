# TASK-03.01 — Identity domain, ORM mappings and repositories

## Objective
Establish the backend identity persistence foundation using the existing Flyway schema and async Unit of Work.

## Implementation
- Read AGENTS.md and the canonical BRD, HLD, LLD, DATABASE, API_CONTRACTS and IMPLEMENTATION_PLAN documents. Inspect V002 and V012–V014 and the existing database foundation before implementation.
- Implement identity domain entities, enums and policies for tenants, users and sessions as specified. Keep domain independent of SQLAlchemy and FastAPI.
- Add SQLAlchemy 2.x mappings matching the applied schema exactly, including composite ownership relationships, types and nullability. Flyway remains the exclusive schema owner; no create_all/drop_all or migration edits.
- Define focused identity repository ports and async PostgreSQL adapters. Use the existing Unit of Work and caller-owned session; repositories must not commit. Use narrow approved security functions for pre-authentication operations where applicable; never bypass RLS or expose password hashes through ordinary reads.
- Keep tenant/user context trusted and transaction-local. Do not introduce generic repository abstractions, privileged runtime credentials or new grants without approval.
- Add domain unit tests and real PostgreSQL integration tests for mapping compatibility, permitted repository operations, cross-user/tenant denial, missing context, and rollback. Use disposable fixtures and the existing harness. If a required operation conflicts with current grants or schema, report it and request a decision before changing design.

## Out of scope
Password hashing implementation, bootstrap CLI, login/session issuance, HTTP endpoints, frontend, new migrations and unrelated refactors.

## Verification and expected behavior
1. Run backend pytest, including real PostgreSQL identity integration tests via the documented disposable workflow. Expect all tests to pass, no silent skips in the integration run, and no local fixture pollution.
2. Run Ruff lint/format checks, mypy, lockfile and git diff checks. Expect success.
3. Run Flyway info and validate against local PostgreSQL. Expect V001–V014 unchanged and no pending migrations.
4. Review identity mappings against V002 and security functions/grants. Expect matching columns and restricted access; no ORM-generated DDL.
5. Check /health/live and /health/ready. Expect HTTP 200 with the existing healthy stack.
6. Review git diff. Expect only scoped backend, test and necessary documentation changes; no secrets.

Report files, execution flow, decisions, actual test results, limitations and exact manual commands with expected results. Stop at READY_FOR_REVIEW or BLOCKED. Do not commit, push or start the next task.
