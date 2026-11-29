# TASK-01.06 — Foundation verification

## Objective
Close Stage 01 with a reproducible local foundation. Follow AGENTS.md and canonical design documents. This is a verification task, not a feature task.

## Scope
- Review Stage 01 deliverables, README startup instructions, dependency lockfiles, environment template and ignore rules.
- Verify Compose configuration and locked runtime/development builds. Preserve existing volumes and credentials. PostgreSQL must remain bound to 127.0.0.1:5433 (container 5432); Valkey remains internal. DBeaver is the database UI.
- Run all backend tests, Ruff lint/format and mypy in Linux using backend-dev. Run frontend npm ci, lint, typecheck, tests and production build using existing scripts.
- Verify backend OpenAPI, Swagger, liveness, readiness, request ID correlation and sanitized logs. Verify readiness fails and recovers independently for PostgreSQL and Valkey without restarting backend; restore services even if checks fail.
- Verify frontend shell, Overview, unknown route, light/dark/system theme and persistence. No business API integration is required yet.
- Check git diff --check, tracked files and ignore rules for secrets, local environments, caches and generated output. Never print secrets. Confirm README commands match actual service names and scripts.
- Fix only small foundation defects within existing architecture; report larger issues for approval. Do not suppress failing checks or weaken host security. No Flyway/schema changes, business features, CI/CD, AWS, new services or unnecessary dependencies.

## Acceptance criteria
All applicable automated checks pass; local stack is healthy; frontend builds and renders; documentation is reproducible; no secrets or generated artifacts are tracked. Report exact commands, results, changes and any remaining warnings or blockers. Distinguish automated from manual verification. Stop after this task; do not commit, push or start Stage 02.

## Manual verification (developer)
Run from repository root in PowerShell:

```powershell
docker compose config --quiet
docker compose up -d --build --wait postgres valkey backend
docker compose ps
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
docker compose --profile dev build backend-dev
docker compose --profile dev run --rm --no-deps backend-dev pytest
docker compose --profile dev run --rm --no-deps backend-dev ruff check .
docker compose --profile dev run --rm --no-deps backend-dev ruff format --check .
docker compose --profile dev run --rm --no-deps backend-dev mypy src
git diff --check
git status --short
```
Expected: healthy services, both HTTP 200, all quality checks exit 0, no unexpected changes.

```powershell
cd apps/web
npm ci
npm run lint
npm run typecheck
npm run test -- --run
npm run build
npm run dev
```
Use the existing package scripts if their names or test flags differ; document the exact working commands. Expected: all checks pass and Vite starts. Open its reported local URL; verify Overview, unknown route, theme switching and persistence after reload. Open http://127.0.0.1:8000/docs and verify health routes. Reconnect DBeaver to contextops on localhost:5433 using existing local credentials. Verify `SELECT 1;` succeeds. Do not reset volumes.

After developer acceptance only: commit any task changes locally, verify clean working tree, then perform the first Stage 01 push separately.
