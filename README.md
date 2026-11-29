# ContextOps

ContextOps is a planned enterprise knowledge and Gmail assistant. Employees will be able to search company documents, understand Gmail conversations, and prepare replies grounded in company knowledge. Every Gmail write will require explicit employee approval.

The repository currently contains the project foundation and design documents. The FastAPI backend skeleton runs locally.

## Planned stack

- Python 3.12, FastAPI, SQLAlchemy, Celery, and Valkey for the backend and workers
- React, TypeScript, Vite, and Tailwind for the web application
- PostgreSQL 17, pgvector, full-text search, and Flyway for data and retrieval
- LangGraph and local Ollama for agent orchestration and inference
- The Python MCP SDK and Gmail API for the private Gmail integration
- Docker Compose for local infrastructure

## Repository layout

- `apps/` holds the backend, web application, and Gmail MCP service directories.
- `database/` holds the Flyway migration directory.
- `infra/` holds the local Docker infrastructure directory.
- `scripts/` is reserved for development and maintenance scripts.
- `tests/` holds directories for end-to-end tests, AI evaluations, and performance checks.
- `tasks/` holds implementation assignments, starting with [TASK-01.01](tasks/stage-01/TASK-01.01.md).
- `docs/` holds the [business requirements](docs/BRD.md), [high-level design](docs/HLD.md), [low-level design](docs/LLD.md), [database design](docs/DATABASE.md), [API contracts](docs/API_CONTRACTS.md), and [implementation plan](docs/IMPLEMENTATION_PLAN.md).

See [AGENTS.md](AGENTS.md) for engineering and review instructions.

## Backend startup

With Python 3.12 and uv available, run from the repository root so settings can read the root `.env`. Environment variables override that file. Use a free local port for native startup if the Compose backend is running.

```powershell
uv sync --project apps/backend --locked
uv run --project apps/backend python -m uvicorn contextops.main:app --host 127.0.0.1 --port 8000 --no-access-log --loop asyncio:SelectorEventLoop
```

Settings accept `CONTEXTOPS_ENV` (`local`, `test`, or `production`), uppercase `LOG_LEVEL`, and `READINESS_TIMEOUT_SECONDS` (0.05 to 5, default 1). PostgreSQL defaults to the IPv4 loopback address `127.0.0.1:5433` with database `contextops` and the local bootstrap user `contextops_admin`. Its probe requires `POSTGRES_PASSWORD`. To override the address and identity, set `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, and `POSTGRES_USER`. The native Valkey probe is unavailable by default because Valkey has no host port. Compose supplies `VALKEY_HOST=valkey`, `VALKEY_PORT=6379`, and `POSTGRES_HOST=postgres` with `POSTGRES_PORT=5432`. Use Compose to verify both dependencies together.

Open [Swagger UI](http://127.0.0.1:8000/docs) to inspect the API. The explicit selector loop supports async Psycopg on Windows. Uvicorn access logging is disabled in both startup modes because the backend already emits one structured JSON log per request.

## Frontend startup

With Node.js 24 LTS and npm 11 available, run from the repository root.

```powershell
cd apps/web
npm ci
npm run lint
npm run typecheck
npm test
npm run build
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Open [ContextOps](http://127.0.0.1:5173/). The Overview and theme control run independently of the backend.

## Local Docker infrastructure

Start Docker Desktop in Linux container mode. Run these commands from the repository root in PowerShell. Set a local password in `.env` before the first startup. Compose uses that password to initialize PostgreSQL on an empty volume.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Edit .env and replace the local-only placeholder before continuing.
docker compose config --quiet
docker compose up -d --build --wait postgres valkey backend
docker compose ps
docker compose exec postgres pg_isready -U contextops_admin -d contextops
docker compose exec valkey valkey-cli ping
```

| Component | Image tag | Purpose |
| --- | --- | --- |
| PostgreSQL and pgvector | `pgvector/pgvector:0.8.7-pg17-bookworm` | PostgreSQL 17 with the vector extension files available |
| Flyway | `redgate/flyway:11.20.0` | One-shot PostgreSQL migrations using the free Community tier, which requires no license key |
| Valkey | `valkey/valkey:8.1.12-alpine` | Pinned 8.1 patch release with append-only persistence |
| Backend | `python:3.12.16-slim-bookworm` | Exact Python 3.12 patch release on slim Debian |
| Build tooling | `ghcr.io/astral-sh/uv:0.13.10` | Pinned uv for installing the existing lockfile |

In DBeaver, connect to PostgreSQL at `127.0.0.1:5433` with database `contextops`, user `contextops_admin`, and the existing password from `.env`. Compose services can address PostgreSQL at `postgres:5432` and Valkey at `valkey:6379`.

```sql
SELECT 1;
SELECT current_database(), current_user;
SELECT name, default_version, installed_version
FROM pg_available_extensions
WHERE name = 'vector';
```

Expect `contextops` and `contextops_admin`. On a fresh volume, `vector` is available and its `installed_version` is null until database provisioning. PostgreSQL should accept connections, and Valkey should return `PONG`.

Open [Swagger UI](http://127.0.0.1:8000/docs). Expect OpenAPI version metadata for ContextOps API `0.1.0` and an HTTP `404` from `curl.exe -i http://127.0.0.1:8000/nonexistent`. Use the native Vite commands above for the frontend. Ollama runs on the host when needed by later tasks.

### Provision database roles and run Flyway

From the repository root, open the ignored file with `notepad.exe .env`. Keep the existing `POSTGRES_PASSWORD` and add or replace the four `CONTEXTOPS_*_PASSWORD` placeholders shown in `.env.example`. Use a password manager to generate distinct values and paste them directly into the file. Use single-quoted Compose dotenv values for literal characters such as `$` and `#`. Escape an embedded single quote as `\'`. Save the file before running the commands below.

```powershell
docker compose config --quiet
docker compose up -d --wait postgres
docker compose run --rm db-provision
docker compose run --rm flyway info
docker compose run --rm flyway migrate
docker compose run --rm flyway validate
docker compose run --rm flyway migrate
curl.exe -i http://127.0.0.1:8000/health/ready
```

Check `$LASTEXITCODE` immediately after each command. Expect 0 on success. A nonzero exit means the step failed. Resolve it before continuing. Provisioning works on an initialized volume and creates missing roles in one transaction. Repeating it preserves existing role passwords. Changing `.env` alone does not rotate a password. For explicit local rotation, open an admin session with `docker compose exec postgres psql -X -U contextops_admin -d contextops`, run `\password contextops_app` (substitute the role being rotated), and update the matching `.env` value after PostgreSQL accepts the new password. Run one-shot services again to pick up the new value.

Flyway connects as `contextops_migrator`, with database-level `CREATE` to own the history and application schemas. Compose automatically selects the `db-tools` profile when you name one of its services. Run Flyway before starting workloads that depend on the migrated schema. The current backend uses the bootstrap credential temporarily for its readiness-only `SELECT 1`. The database foundation tasks own runtime credential cutover and the startup gate. Dispatcher, MCP and checkpointer logins follow their service lifecycles.

The packaged pgvector extension requires a superuser. The bootstrap command installs it idempotently in `public`, where access remains restricted. V001 verifies that placement and creates the application schemas. V002 creates the identity tables. Expect validation to succeed and the second migrate to report the schema is up to date. Readiness should return HTTP 200 with both dependencies up when the backend and Valkey are running.

After provisioning and migrating, connect to `127.0.0.1:5433` in DBeaver as `contextops_admin` on database `contextops` and run the following queries.

```sql
SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolcanlogin
FROM pg_roles WHERE rolname LIKE 'contextops%' ORDER BY rolname;

SELECT r.rolname,
       pg_has_role(r.rolname, 'contextops_admin', 'SET') AS can_set_admin,
       pg_has_role(r.rolname, 'contextops_migrator', 'SET') AS can_set_migrator,
       has_database_privilege(r.rolname, 'contextops', 'CONNECT') AS can_connect,
       has_database_privilege(r.rolname, 'contextops', 'CREATE') AS can_create_schema,
       has_database_privilege(r.rolname, 'contextops', 'TEMP') AS can_create_temp,
       has_schema_privilege(r.rolname, 'public', 'USAGE') AS can_use_public,
       has_schema_privilege(r.rolname, 'public', 'CREATE') AS can_create_in_public
FROM pg_roles AS r
WHERE r.rolname IN ('contextops_app', 'contextops_worker', 'contextops_maintenance');

SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';

SELECT schema_name, schema_owner FROM information_schema.schemata
WHERE schema_name IN ('identity', 'knowledge', 'agent', 'integrations',
                      'actions', 'infra', 'audit', 'checkpoints')
ORDER BY schema_name;

SELECT table_name FROM information_schema.tables
WHERE table_schema = 'identity' ORDER BY table_name;

SELECT version, description, success FROM flyway_history.flyway_schema_history
WHERE version IS NOT NULL ORDER BY installed_rank;

SELECT count(*) FROM identity.tenants;
SELECT count(*) FROM identity.users;
SELECT count(*) FROM identity.sessions;
```

Expect all four provisioned logins to lack the elevated flags in the first query. For the three runtime roles, expect only `can_connect` to be true in the second query. Expect vector 0.8.7 on a fresh instance, eight application schemas owned by `contextops_migrator`, three identity tables, two successful versioned migrations, and zero rows in the identity tables before seeding.

Connect as each of the three runtime roles using the credentials you set in `.env`. Run `SELECT current_user, current_database();` and expect the selected role and `contextops`. Execute each probe in its own transaction and roll back after it succeeds or fails.

```sql
BEGIN;
CREATE SCHEMA task_02_01_probe;
ROLLBACK;

BEGIN;
SET ROLE contextops_admin;
ROLLBACK;

BEGIN;
SET ROLE contextops_migrator;
ROLLBACK;
```

As each runtime role, expect permission denied for all three probes. As the migrator, the schema creation should succeed and roll back. For an additional check, run `git diff --check` and `git check-ignore .env`. Expect both to exit 0 and the second command to print only the file name.

As `contextops_app`, run `SELECT * FROM identity.users;` separately and expect permission denied. Runtime identity grants are added by a later migration.

Run the rollback-only identity constraint checks from PowerShell after migrating.

```powershell
Get-Content -Raw tests/integration/verify_identity_migrations.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops
```

Expect exit 0 and a final `ROLLBACK`. The checks use synthetic rows to exercise valid inserts, duplicate values, invalid role and status values, and tenant ownership.

### Verify backend health and request logs

```powershell
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
curl.exe -i -H "X-Request-ID: manual-check-001" http://127.0.0.1:8000/health/live
docker compose logs --tail 50 backend
```

Compose waits for backend liveness when starting with `--wait`. Liveness returns HTTP 200 with `{"status":"ok"}` without probing dependencies. Readiness returns HTTP 200 with `{"status":"ready","dependencies":{"postgres":"up","valkey":"up"}}` when both dependencies respond. Check for the echoed ID and a JSON log with `request_id`, `event`, `timestamp`, `level`, `method`, `route`, `status`, and `duration_ms`.

Run `docker compose stop valkey`, then retry both health requests. Expect liveness to stay at 200 and readiness to return 503 with `status: "not_ready"` and Valkey marked `down`. Run `docker compose up -d --wait valkey` and confirm readiness returns to 200. Repeat with `postgres` in place of `valkey` and reconnect DBeaver on port 5433.

Run the backend checks in the Linux development image from the repository root:

```powershell
docker compose --profile dev build backend-dev
docker compose --profile dev run --rm --no-deps backend-dev pytest
docker compose --profile dev run --rm --no-deps backend-dev ruff check .
docker compose --profile dev run --rm --no-deps backend-dev ruff format --check .
docker compose --profile dev run --rm --no-deps backend-dev mypy src
```

Run `docker compose down` to stop the stack and retain both named volumes. To verify persistence, restart with `docker compose up -d --wait postgres valkey backend` and reconnect in DBeaver.
