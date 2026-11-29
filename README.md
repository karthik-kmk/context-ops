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
| Valkey | `valkey/valkey:8.1.12-alpine` | Pinned 8.1 patch release with append-only persistence |
| Backend | `python:3.12.16-slim-bookworm` | Exact Python 3.12 patch release on slim Debian |
| Build tooling | `ghcr.io/astral-sh/uv:0.13.10` | Pinned uv for installing the existing lockfile |

In DBeaver, connect to PostgreSQL at `127.0.0.1:5433` with database `contextops`, user `contextops_admin`, and the password from `.env`. The bootstrap user is for local administration. Stage 02 provisions the restricted application role and installs the extension through Flyway. Compose services can address PostgreSQL at `postgres:5432` and Valkey at `valkey:6379`.

```sql
SELECT 1;
SELECT current_database(), current_user;
SELECT name, default_version, installed_version
FROM pg_available_extensions
WHERE name = 'vector';
```

Expect `contextops`, `contextops_admin`, and a `vector` row with a null `installed_version` on a fresh volume. PostgreSQL should accept connections, and Valkey should return `PONG`.

Open [Swagger UI](http://127.0.0.1:8000/docs). Expect OpenAPI version metadata for ContextOps API `0.1.0` and an HTTP `404` from `curl.exe -i http://127.0.0.1:8000/nonexistent`. Use the native Vite commands above for the frontend. Ollama runs on the host when needed by later tasks.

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
