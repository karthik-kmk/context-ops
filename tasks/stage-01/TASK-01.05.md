# TASK-01.05 — Configuration, structured logging and health endpoints

## Objective
Add the backend's configuration, request correlation, structured logging and operational health checks to the existing FastAPI skeleton.

## Prerequisites and references
TASK-01.01–01.04 accepted. Read root AGENTS.md and relevant HLD, LLD, DATABASE and API_CONTRACTS sections. Inspect existing Compose, Dockerfile, lockfile, settings and app factory before editing. Preserve PostgreSQL host mapping 127.0.0.1:5433:5432 and DBeaver access.

## Scope
- Add typed settings in shared/config.py using Pydantic Settings; validate environment, log level, PostgreSQL and Valkey connection settings and bounded readiness timeout. Use explicit configuration injection in the application factory. No secrets in defaults, repr, logs or responses. Keep local startup instructions and .env.example synchronized; Compose explicitly passes needed variables. Inside Compose use postgres:5432 and valkey:6379, not localhost:5433. Host development uses localhost:5433 for PostgreSQL; Valkey remains internal only.
- Add structured JSON logging using structlog in shared/observability. Include timestamp, level, event, request_id, method, route/path without query string, status and duration where relevant. Generate a request ID when absent; accept only bounded safe incoming X-Request-ID values, return the effective ID in the response. Isolate concurrent request contexts and clear context after each request. Never log headers, cookies, credentials, bodies or raw connection strings. Avoid duplicate request logs and sanitize exception reporting.
- Add GET /health/live (200 when process responds) and GET /health/ready (200 only when PostgreSQL and Valkey respond, otherwise 503). Use the exact response contract in API_CONTRACTS if specified; otherwise use a minimal status and dependency status object without internal details. Liveness must not contact dependencies. Readiness uses bounded async SELECT 1 and PING with independently injectable probes, closes resources on shutdown and does not hold transactions open. No schema checks, migrations, Ollama or Gmail calls. Backend startup and Swagger must remain usable when dependencies are down; readiness reports failure. Use SQLAlchemy async/Psycopg and Redis-compatible client if needed, with minimal locked dependencies consistent with LLD; no ORM entities or repositories yet. Update Compose health checks only if necessary; do not make liveness depend on readiness.
- Update README with native and Compose startup/configuration, logging and health verification. Update existing tests if the app factory signature changes; preserve independent app instances and existing behaviour except OpenAPI now lists health routes.

## Out of scope
Frontend changes, Flyway, schema creation, application database roles, authentication, Celery workers, outbox, full metrics/tracing infrastructure, AWS and CI/CD. Do not expose Valkey to the host or change PostgreSQL port. Do not disable Windows security policies. Do not commit or push.

## Automated verification and acceptance
- Unit tests with injected probes: liveness independent of dependencies; readiness healthy, each dependency down, both down and timeout; sanitized failure responses; request ID generation, propagation, invalid input handling and concurrent isolation; settings validation and secret redaction.
- Real Compose smoke checks for both health endpoints and dependency failure/recovery. Use non-destructive stop/start, never delete volumes. Restore services after tests.
- Run locked dependency sync, pytest, Ruff lint/format and mypy in Linux backend-dev; rebuild images as needed. Report actual outputs and any skipped checks. Existing Starlette warning may remain; do not make unrelated dependency changes.
- Keep changes scoped, check git diff --check and ensure .env remains ignored. Explain files, settings injection, middleware lifecycle and probe execution flow in completion report.

## Completion instructions
Follow AGENTS.md. Stop after this task, report READY_FOR_REVIEW or BLOCKED and wait for developer approval. Developer commits locally and pushes only after Stage 01 completion. Do not execute Git commits or pushes.

## Manual verification (PowerShell, repository root)
1. Start stack: `docker compose up -d --build --wait postgres valkey backend` then `docker compose ps`.
2. Run `curl.exe -i http://127.0.0.1:8000/health/live` and `curl.exe -i http://127.0.0.1:8000/health/ready`.
3. Run `curl.exe -i -H "X-Request-ID: manual-check-001" http://127.0.0.1:8000/health/live` and `docker compose logs --tail 50 backend`.
4. Run `docker compose stop valkey`, repeat both health requests, then `docker compose start valkey` and repeat readiness once Valkey is healthy. Repeat the same sequence for postgres. Do not remove volumes.
5. Open http://127.0.0.1:8000/docs; verify both health routes. Reconnect DBeaver at localhost:5433 after restart.
6. Run `docker compose --profile dev build backend-dev`, then `docker compose --profile dev run --rm --no-deps backend-dev pytest`, `docker compose --profile dev run --rm --no-deps backend-dev ruff check .`, `docker compose --profile dev run --rm --no-deps backend-dev ruff format --check .`, and `docker compose --profile dev run --rm --no-deps backend-dev mypy src`.
7. Run `git diff --check`, `git status --short`, `git check-ignore .env`.

## Expected behaviour
- All services start; both health endpoints return HTTP 200 with healthy dependencies.
- Responses include X-Request-ID; supplied safe ID is echoed and appears in structured JSON logs. No secrets or raw connection strings appear.
- Stopping either dependency leaves liveness at 200 and readiness returns 503 within the configured bounded timeout, with sanitized dependency status. Restart restores readiness to 200 without restarting the API. Swagger remains available.
- DBeaver reconnects on port 5433; no schema or data changes. Valkey has no published host port.
- All automated checks exit zero; .env is ignored; no unrelated files changed. If any expected behaviour fails, report it and stop for review rather than proceeding.
