# TASK-01.04 — Local Docker Compose infrastructure

## Objective
Provide reproducible local PostgreSQL, Valkey and backend containers; complete the deferred backend mypy check in Linux.

## Prerequisites and references
TASK-01.01–01.03 accepted. Read AGENTS.md, docs/HLD.md, docs/LLD.md, docs/DATABASE.md and docs/IMPLEMENTATION_PLAN.md. Inspect existing backend pyproject and uv.lock before changing anything.

## Scope
- Root compose.yaml, .env.example, backend Dockerfile and .dockerignore, README startup instructions.
- PostgreSQL 17 with pgvector available (use a compatible pgvector/pgvector pg17 image); Valkey using a pinned compatible stable image. Record selected image versions and rationale. Use named persistent volumes and health checks (pg_isready and valkey-cli ping).
- PostgreSQL host port **5433:5432**; bind to loopback (`127.0.0.1:5433:5432`). Internal services use `postgres:5432`, never host port 5433. DBeaver is the user's database UI; do not add pgAdmin or Adminer.
- Local database name contextops, bootstrap username contextops_admin, password supplied via ignored .env; .env.example contains a clearly marked local-only placeholder. Do not use the bootstrap account as the future application CRUD role. Stage 02 owns role provisioning and Flyway migrations.
- Valkey internal port 6379, no host exposure needed. Backend host port 8000, loopback only. Backend listens on 0.0.0.0 inside its container. Keep frontend Vite and Ollama native on host; no frontend container required.
- Backend Python 3.12 Linux image, uv pinned compatible with existing lock, install using locked dependencies, non-root runtime, exec-form startup. Include a development/test build target or equivalent Compose profile for pytest, Ruff and mypy. Exclude host .venv, caches and secrets from build context. Do not change locked Python dependencies solely to work around Windows policy.
- Backend skeleton remains independent of database and Valkey at this stage. Do not add fake readiness endpoints or database clients. TASK-01.05 owns configuration/logging/health endpoints.
- No Flyway execution, application schema, Celery workers, MCP server, AWS or CI/CD in this task. Do not create tables or extensions via init scripts. Stage 02 owns schema creation, including CREATE EXTENSION vector.

## Automated verification
Run docker compose config --quiet, build backend runtime and development target, start services, verify container health, run pytest, Ruff lint/format and mypy in Linux development container using existing configuration. Verify OpenAPI returns 200 and unknown route returns 404. Report actual results and any unavailable Docker prerequisites; do not claim unrun checks passed. Ensure .env is ignored and .env.example tracked. No destructive volume removal.

## Acceptance criteria
Compose starts all three services; PostgreSQL is reachable on host 5433 and has vector extension available; Valkey returns PONG; backend Swagger loads; data survives ordinary compose down/up; Linux mypy passes or task is blocked with evidence. No credentials committed. Document exact image tags and development check commands in README.

## Manual verification (PowerShell, repository root)
1. Run `docker version` and `docker compose version`; Docker Desktop must be running in Linux container mode.
2. If .env does not exist, run `Copy-Item .env.example .env` and set a local password. Do not overwrite an existing .env.
3. Run `docker compose config --quiet`, then `docker compose up -d --build postgres valkey backend` and `docker compose ps` (use these service names).
4. Run `docker compose exec postgres pg_isready -U contextops_admin -d contextops` and `docker compose exec valkey valkey-cli ping`.
5. In DBeaver create a PostgreSQL connection: host localhost, port 5433, database contextops, username contextops_admin, password from .env. Test Connection. Run `SELECT current_database(), current_user;` and `SELECT name, default_version, installed_version FROM pg_available_extensions WHERE name = 'vector';`.
6. Open http://127.0.0.1:8000/docs; run `curl.exe -i http://127.0.0.1:8000/nonexistent`.
7. Run the exact Linux development-container mypy/pytest/Ruff commands supplied in README and the completion report.
8. Run `docker compose down` (without -v), then `docker compose up -d postgres valkey backend`; reconnect DBeaver and check services. Run `git status --short` and `git check-ignore .env`.

## Expected behaviour
- Compose validates; PostgreSQL and Valkey healthy; backend running. No conflict with host PostgreSQL on 5432.
- pg_isready reports accepting connections; Valkey prints PONG.
- DBeaver connects to contextops as contextops_admin. vector is available, installed_version may be NULL until Stage 02. No application tables yet.
- Swagger shows ContextOps API 0.1.0; unknown route returns 404.
- Linux pytest passes existing three tests; Ruff passes; mypy reports no issues (otherwise report blocker).
- Named volumes survive down/up; .env is ignored. No secrets in tracked files.

## Completion instructions
Follow AGENTS.md. Report changed files, execution flow, image choices, actual checks, blockers and exact manual commands. Stop for user review. Do not commit, push or start the next task. User commits locally after verification and pushes only after Stage 01.
