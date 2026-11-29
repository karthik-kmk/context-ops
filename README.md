# ContextOps

ContextOps is a planned enterprise knowledge and Gmail assistant. Employees will be able to search company documents, understand Gmail conversations, and prepare replies grounded in company knowledge. Every Gmail write will require explicit employee approval.

The repository currently contains the project foundation and design documents. Application services, database migrations, and local startup are pending.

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
