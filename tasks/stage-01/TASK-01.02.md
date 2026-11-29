# TASK-01.02 — Backend application skeleton

## Objective
Create a minimal runnable FastAPI backend with the agreed feature-first architecture. No business functionality yet.

## Prerequisites and references
TASK-01.01 accepted. Read root AGENTS.md, docs/HLD.md, docs/LLD.md and docs/IMPLEMENTATION_PLAN.md. Report conflicts before proceeding.

## Implementation scope
- Work in apps/backend. Create pyproject.toml using Python 3.12 and uv, with a reproducible uv.lock. Use FastAPI, Uvicorn, Pydantic v2; dev dependencies pytest, HTTPX, Ruff and mypy. Select compatible versions and report them. Do not install unrelated dependencies.
- Use src/contextops package layout with explicit package initialization. Configure packaging so imports work after uv sync, without PYTHONPATH hacks.
- Create modules/{identity,documents,retrieval,agent,integrations,actions,audit}, shared and bootstrap packages. Keep placeholders minimal; do not generate empty layers for every module.
- Implement bootstrap/api.py with create_app() returning a FastAPI instance; main.py exposes app = create_app(). Set title ContextOps API and version 0.1.0. Keep OpenAPI/docs enabled for local development. No business routes yet; /openapi.json is sufficient to verify startup. Health endpoints belong to TASK-01.05.
- Configure Ruff, mypy and pytest in pyproject.toml. Add tests/unit/test_app.py using FastAPI TestClient to verify OpenAPI returns 200, expected title and version, and an unknown route returns 404. Verify app factory can create independent instances.
- Remove obsolete apps/backend/.gitkeep if no longer needed. Update README with backend startup commands only. Ensure virtual environments and caches are ignored.

## Constraints and out of scope
No frontend, Docker, database, ORM models, migrations, authentication, Celery, RAG, MCP, logging/configuration framework or external services. No paid dependencies. No schema creation. No speculative abstractions. Do not modify existing design decisions. If Python/uv or network access is unavailable, report the blocker rather than claiming verification succeeded.

## Automated verification and acceptance
From apps/backend run `uv sync --locked`, `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, and `uv run mypy src`. All must pass for acceptance. Generate the lockfile first using uv lock. Report actual commands/results and any unexecuted checks. Backend must start without external services. No unrelated files changed.

## Completion instructions
Follow AGENTS.md. Explain package structure, app factory, entrypoint, dependency locking and test execution flow. Report changed files, decisions, limitations and READY_FOR_REVIEW or BLOCKED. Stop after this task. Do not commit or push; developer commits locally after acceptance and pushes only at stage completion.

## Manual verification (PowerShell)
From repository root:

```powershell
cd apps/backend
uv --version
uv sync --locked
uv run python --version
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run uvicorn contextops.main:app --host 127.0.0.1 --port 8000
```

While the server runs, open http://127.0.0.1:8000/docs in a browser. In another PowerShell terminal:

```powershell
(Invoke-RestMethod http://127.0.0.1:8000/openapi.json).info
curl.exe -i http://127.0.0.1:8000/nonexistent
```

Stop Uvicorn with Ctrl+C. From the repository root run `git status --short` and inspect changes before committing locally.

## Expected behaviour
- uv is available; Python reports 3.12.x; locked dependency installation succeeds.
- Tests, lint, formatting and type checks pass with exit code 0.
- Uvicorn starts on localhost:8000 without PostgreSQL, Valkey, Ollama or Gmail.
- Swagger UI loads; OpenAPI info reports ContextOps API and 0.1.0. No business endpoints yet.
- Unknown route returns HTTP 404 with FastAPI's default error response (custom error handling is deferred).
- Ctrl+C stops the server cleanly. Git shows only scoped backend/task/README changes, no .venv or generated caches.
- Review the app factory and entrypoint before accepting. Suggested local commit: `chore: scaffold FastAPI backend`. Do not push yet.
