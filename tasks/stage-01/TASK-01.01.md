# TASK-01.01 — Initialize ContextOps monorepo

## Objective
Establish the repository structure and documentation baseline. Do not implement application functionality.

## Prerequisites
- Open the ContextOps repository in Codex. Use the existing repository if one exists.
- Developer supplies the finalized design documents. Do not invent missing specifications.

## References
Read root AGENTS.md and docs/IMPLEMENTATION_PLAN.md first, then the supplied BRD, HLD, LLD, DATABASE and API_CONTRACTS documents as relevant. If AGENTS.md is missing, stop and request it before modifying the repository. Report conflicts or missing documents.

## Implementation scope
1. Inspect existing files and Git status. Preserve existing work. Initialize Git only if the directory is not already a repository; do not create a nested repository.
2. Organize supplied documentation without rewriting its contents.
3. Establish the following directory layout. Use .gitkeep only for otherwise empty directories that need tracking.

```text
contextops/
├── AGENTS.md
├── README.md
├── .gitignore
├── docs/
│   ├── BRD.md
│   ├── HLD.md
│   ├── LLD.md
│   ├── DATABASE.md
│   ├── API_CONTRACTS.md
│   └── IMPLEMENTATION_PLAN.md
├── tasks/stage-01/TASK-01.01.md
├── apps/backend/
├── apps/web/
├── apps/gmail-mcp/
├── database/migrations/
├── infra/docker/
├── scripts/
└── tests/
    ├── e2e/
    ├── evaluations/
    └── performance/
```

4. Create or extend root .gitignore for Python caches, virtual environments, Node dependencies, build outputs, coverage, local IDE files, .env files (allow .env.example), private keys and local runtime data. Never remove existing tracked files merely because they match ignore rules. Report any tracked secrets without printing their values.
5. Create a concise README explaining the product, planned stack, documentation locations and current foundation-only status. Do not advertise unimplemented features as working or provide unverified startup commands.
6. Preserve this task file in the indicated tasks directory.

## Out of scope
- FastAPI, React, MCP server or dependency installation.
- Docker Compose, database migrations, authentication or RAG implementation.
- AWS, CI/CD, remote repository creation or GitHub configuration.
- TESTING.md (deferred).
- Git staging, commits or pushes. The developer handles these manually.

## Automated verification
No application test suite exists yet. Verify required directories and supplied documents exist, inspect Git status, and check ignore rules using git check-ignore. Report actual results; do not claim application tests passed.

## Acceptance criteria
- Repository layout matches the agreed architecture.
- All seven finalized design/instruction files are present in their correct locations, unchanged in substance.
- README accurately describes current status.
- Local credentials, dependencies and generated artifacts are ignored.
- No unrelated changes, installed dependencies, application code, commits or pushes.
- Missing prerequisites are reported as BLOCKED rather than fabricated.

## Completion report
Follow AGENTS.md. Explain the purpose of each top-level directory, files changed, commands executed, actual verification results and known limitations. Mark READY_FOR_REVIEW or BLOCKED. Stop after this task.

## Manual verification — developer
Run from the repository root in PowerShell:

```powershell
git status --short
git rev-parse --show-toplevel
Get-ChildItem -Force
Get-ChildItem docs -Name
Get-Content README.md
Get-Content AGENTS.md
Get-Content .gitignore
$paths = @('apps/backend','apps/web','apps/gmail-mcp','database/migrations','infra/docker','scripts','tests/e2e','tests/evaluations','tests/performance','tasks/stage-01/TASK-01.01.md')
$paths | ForEach-Object { "$_ : $(Test-Path $_)" }
git check-ignore --no-index .env apps/backend/.venv/probe apps/web/node_modules/probe apps/backend/__pycache__/probe local.key
git check-ignore --no-index .env.example
```

## Expected behaviour
- Git root is the ContextOps repository; status shows only expected changes (plus any pre-existing developer changes).
- AGENTS.md and README.md are at root; docs contains the six design/plan files listed above.
- Every Test-Path result is True.
- First check-ignore prints all five probe paths; the second prints nothing and exits 1 (example env file is not ignored).
- README contains no claims that application functionality is already implemented.
- No server startup or database test is expected at this stage.

After reviewing and understanding the changes, manually stage only intended files, commit (suggested message: `chore: initialize ContextOps monorepo`) and push to your configured GitHub remote. Codex must not perform these actions or start TASK-01.02. Developer approval is required before proceeding.
