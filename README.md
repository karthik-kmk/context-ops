# ContextOps

ContextOps supports document search, knowledge conversations and Gmail agent workflows. Every Gmail write, including draft creation, requires approval of the exact action version. Delivery defaults to disabled.

## Local operator startup through V027

Use PowerShell at the repository root with Docker Desktop in Linux container mode.
The stage-specific examples below describe individual checks. Use **V027** for
the integrated stack, even where an older example names its original migration.

1. Follow [local infrastructure](#local-docker-infrastructure) to create the ignored
   `.env` only if missing. Set distinct database passwords for PostgreSQL, migrator,
   app, worker and maintenance. Configure dispatcher, checkpointer and MCP passwords
   before provisioning if using those roles. Keep existing credentials on upgrades.
2. Use the [browser settings](#connect-the-normal-frontend-to-the-local-identity-api)
   for tenant, CSRF secret, allowed origin and local cookies. Use
   `http://127.0.0.1:5173` in Vite and the browser. Vite proxies `/api/v1` to
   `http://127.0.0.1:8000`. For OAuth register that API host with the exact
   [callback path and Google test client settings](docs/GMAIL_OAUTH.md).
   Leave the four Gmail settings empty together when unused.
3. Follow [provisioning](#provision-database-roles-and-run-flyway). Inspect
   Flyway info before applying approved migrations. Expect successful validation
   through V027 and no pending migrations. Compose gates backend, MCP, workers,
   dispatcher and maintenance on successful Flyway exit. Starting these services
   can apply pending migrations. Provisioning is a separate operator step.
4. [Bootstrap the first administrator](#bootstrap-the-first-administrator) on a
   fresh installation and [start Vite](#frontend-startup). Check both API probes
   below. Add only the services needed for the intended review.

| Capability | Compose selection and prerequisites |
| --- | --- |
| API and browser | Base `compose.yaml`, PostgreSQL, Valkey and backend. Native API startup alone cannot reach Compose-only Valkey. |
| Document ingestion | [Provision Docling and BGE](#enable-local-ingestion) under `INGESTION_MODELS_HOST` mounted read-only at `/models`. Use `ingestion-runtime`, `INGESTION_ENABLED=true`, `ingestion-worker` (worker profile, ingestion queue) and dispatcher. |
| Search and chat | Add `compose.retrieval.yaml` with [verified BGE and optional MiniLM directories](#run-the-local-knowledge-search-api) mounted read-only at `/retrieval/bge` and `/retrieval/minilm`. For chat configure [host Ollama](docs/OLLAMA.md), reachable from containers, and `INTERACTIVE_ENABLED=true`. The interactive profile consumes the interactive queue. AGENT needs the checkpointer login. |
| Delivery | The dispatcher profile runs `outbox-dispatcher`. It checks PostgreSQL and Valkey and publishes enabled work only while the corresponding worker readiness key is fresh. Enabling a queue can release older work. |
| Maintenance | The worker profile also includes `maintenance`. It polls PostgreSQL directly every minute after each batch, independently of ingestion and Celery. It shares `document_data` with the API and ingestion worker. Starting it permits physical deletion and retention cleanup. Select services explicitly to omit it. |
| Gmail reads | Follow [private MCP setup](docs/GMAIL_OAUTH.md#private-gmail-mcp-initialization-stage-10). Add `compose.gmail.yaml` for the API signer and `compose.agent.yaml` after retrieval for worker Gmail access. The gmail profile runs `gmail-mcp` with no published port. It binds on the internal gmail network and uses a separate egress bridge. |
| Action delivery | Leave `ACTIONS_ENABLED=false` and omit the actions profile. Only the dedicated action worker consumes the actions queue. Approved agent resumes use the interactive queue. See [controlled verification](#stage-1203-action-delivery). |

For an integrated **local fixture** review after configuring the above mounts,
keys, credentials and ingestion/interactive flags, use the same file order for
each command. Review the data eligible for cleanup before including maintenance.
Use quiet validation to avoid printing interpolated secrets.

```powershell
$env:ACTIONS_ENABLED = 'false'
$stack = @('-f','compose.yaml','-f','compose.retrieval.yaml','-f','compose.gmail.yaml','-f','compose.agent.yaml',
           '--profile','worker','--profile','interactive','--profile','dispatcher','--profile','gmail')
docker compose @stack config --quiet
docker compose @stack up -d --build postgres valkey backend gmail-mcp ingestion-worker interactive-worker outbox-dispatcher maintenance
docker compose @stack ps -a
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
```

Stop on any failed command. Expect Flyway to exit 0. Compose probes liveness
(`200 ok`). Readiness requires bounded PostgreSQL and Valkey probes
(`200 ready` or `503 not_ready`). Neither proves worker, model, Google or MCP
availability. Check worker queue banners, dispatcher activity, MCP discovery
and `maintenance_completed` separately. Keep access logging disabled and use
request IDs, route templates and job IDs for diagnosis. Never share OAuth query
strings, headers, prompts, document text or mail bodies.

For shutdown stop submissions and run `docker compose @stack stop outbox-dispatcher`,
then `docker compose @stack stop --timeout 60`. The timeout bounds the grace
period. Worker thread joins have no independent deadline. Forced termination
can interrupt work. Restart with the same configuration and volumes. Check
expired claims and lost queued jobs in PostgreSQL. Never republish an uncertain
external write. A disabled dispatcher does not revoke an existing approval.

### Outstanding Stage 15 verification

- Exercise login, password change, owner isolation, uploads, search, chat,
  cancellation, durable SSE reconnect and approval screens in a browser.
  R1 uses committed SSE events. Provisional token streaming is deferred.
- Measure cold and warm model latency and evaluate retrieval, citations,
  abstention and agent quality separately from deterministic regression.
- Complete the final lock-wait integration checks with competing transactions
  on the same job and action. Release the lock after lease expiry and verify
  the stale claim cannot commit or issue another write. Exercise shutdown and
  broker loss, then run full regression. Expect unauthorized access to fail closed.
- On disposable fixtures check one-hour deleted-document grace, one-day orphan
  grace, active sources, citations, duplicate cleanup and retries. Verify expired
  sessions, OAuth states, 24-hour post-expiry grant retention, terminal checkpoints
  (24 hours), events (7 days), resolved payloads (30 days), metadata and audit
  (90 days). Preserve suspended work, unresolved attempts and required references.
- Verify authenticated TLS for MCP, encrypted database transport and production
  HTTPS/cookies before real token delegation. Local plaintext is for fixtures.
  With a controlled account verify consent, refresh, reads, pagination, disconnect,
  denial and replay protection. Separately authorize each exact draft, send and
  reply. Verify provider IDs, audit, deterministic confirmation and read-only
  reconciliation after ambiguous results. Never infer delivery from acceptance.

### Document source storage

The Linux backend uses the private `document_data` Compose volume mounted at
`/var/lib/contextops/documents`. The image initializes the directory for UID
and GID 10001. Keep the named volume when replacing containers. For a native
Linux backend, create a directory outside the checkout with mode `0700` owned
by the runtime user and set `DOCUMENT_STORAGE_ROOT` to its absolute path. Use
the Linux container for document storage on Windows. Use the authenticated
document download endpoint. Keep the storage directory private.

PDF storage enforces the 25,000,000-byte limit and signature during upload.
Structural, encryption, page-count, and text checks run separately for
ingestion. Each validator instance allows two parser subprocesses at a time.
Each child has a five-second CPU limit, a ten-second wall timeout, and a
512 MiB address-space limit. The private temporary spool needs up to 25 MB
per active check. Parser validation checks supported structure and text
availability. It provides no malware scan or guarantee that later extraction
will succeed. The child runs with the backend OS user's permissions.

Run the focused tests in the Linux development image from the repository root.

```powershell
docker compose --profile dev build backend-dev
docker compose --profile dev run --rm --no-deps backend-dev pytest tests/unit/test_document_storage.py
```

### Review document reads

Start the disposable `-ReviewAuth` environment and upload a COMPANY PDF and
a PRIVATE PDF using the walkthrough below. In Swagger at
`http://127.0.0.1:18003/docs`, call GET `/api/v1/documents` with `limit=1`.
Pass `next_cursor` to the next request with the same filters. Try `q` with a
substring of the name and `status=PENDING` for a new upload. Check the detail
and version history using the uploaded document IDs. Both new uploads should
show a PENDING initial version and no active version.

Sign in separately as an employee after changing their temporary password.
Expect the COMPANY document and its version metadata to be visible. Requests
for the administrator's PRIVATE document and version history return 404.
Using another account's cursor or changing a cursor's filters returns 400.

### Review document lifecycle mutations

Use the disposable `-ReviewAuth` project and administrator cookie jar from the
upload walkthrough. Upload two synthetic PDFs, with COMPANY visibility for the
READY fixture. Use the returned IDs to prepare one READY fixture and one FAILED
fixture. Run this setup only in the named
disposable review project.

```powershell
$project = Read-Host 'Disposable contextops-transactions project name'
if ($project -notmatch '^contextops-transactions-[a-f0-9]{12}$') { throw 'Use the disposable review project' }
$ready = [guid](Read-Host 'READY fixture document ID')
$failed = [guid](Read-Host 'FAILED fixture document ID')
if ($ready -eq $failed) { throw 'Use two uploaded documents' }
@'
BEGIN;
UPDATE knowledge.document_versions SET status = 'READY', page_count = 1
WHERE document_id = :'ready' AND version_number = 1 AND status = 'PENDING';
UPDATE knowledge.documents AS d SET active_version_id = v.id
FROM knowledge.document_versions AS v WHERE d.id = :'ready' AND v.document_id = d.id
  AND v.version_number = 1 AND v.status = 'READY';
UPDATE knowledge.document_versions SET status = 'FAILED', error_code = 'PARSING_FAILED'
WHERE document_id = :'failed' AND version_number = 1 AND status = 'PENDING';
UPDATE infra.jobs AS j SET status = CASE WHEN v.document_id = :'ready' THEN 'SUCCEEDED' ELSE 'FAILED' END
FROM knowledge.document_versions AS v WHERE j.resource_id = v.id AND v.version_number = 1
  AND v.document_id IN (:'ready', :'failed') AND j.job_type = 'DOCUMENT_INGESTION';
COMMIT;
'@ | docker exec -i "$project-postgres-1" psql -X -U contextops_admin -d contextops `
    -v ON_ERROR_STOP=1 -v "ready=$ready" -v "failed=$failed"

$download = New-TemporaryFile
curl.exe -fsS -D - -b $jar.FullName -o $download.FullName "$base/api/v1/documents/$ready/download"
Get-FileHash -LiteralPath $download.FullName -Algorithm SHA256
Remove-Item -LiteralPath $download.FullName

function Invoke-DocumentAction([string]$method, [guid]$id, [string]$operation, [string]$key) {
    $csrf = Get-ReviewCsrf
    curl.exe -si -X $method -b $jar.FullName -H "Origin: $base" -H "X-CSRF-Token: $csrf" `
        -H "Idempotency-Key: $key" "$base/api/v1/documents/$id$operation"
}
$retryKey = [guid]::NewGuid().ToString('N')
Invoke-DocumentAction POST $failed '/retry' $retryKey
Invoke-DocumentAction POST $failed '/retry' $retryKey
Invoke-DocumentAction POST $ready '/reindex' ([guid]::NewGuid().ToString('N'))
Invoke-DocumentAction POST $ready '/reindex' ([guid]::NewGuid().ToString('N'))
```

Expect the download hash to match the original PDF and the headers to include
`attachment` and `private, no-store`. The two retry receipts should match.
The first reindex returns 202, and the second returns
`INGESTION_ALREADY_ACTIVE`. Detail should still show version one as active.
Repeat a company mutation using the employee cookie jar and expect 403.

```powershell
Invoke-DocumentAction DELETE $ready '' ([guid]::NewGuid().ToString('N'))
curl.exe -si -b $jar.FullName "$base/api/v1/documents/$ready"
curl.exe -si -b $jar.FullName "$base/api/v1/documents/$ready/download"
@'
SELECT id, active_version_id, deleted_at IS NOT NULL AS deleted
FROM knowledge.documents WHERE id IN (:'ready', :'failed');
SELECT document_id, version_number, status, ingestion_generation
FROM knowledge.document_versions WHERE document_id IN (:'ready', :'failed')
ORDER BY document_id, version_number;
SELECT j.job_type, j.status, o.status AS outbox_status
FROM infra.jobs j JOIN infra.outbox_events o ON o.job_id = j.id
WHERE j.resource_id = :'ready' OR j.resource_id IN (
    SELECT id FROM knowledge.document_versions WHERE document_id IN (:'ready', :'failed')
)
ORDER BY j.created_at;
SELECT resource_id, event_type, outcome FROM audit.events
WHERE resource_id IN (:'ready', :'failed') ORDER BY created_at;
'@ | docker exec -i "$project-postgres-1" psql -X -U contextops_admin -d contextops `
    -v ON_ERROR_STOP=1 -v "ready=$ready" -v "failed=$failed"
```

Expect delete to return 204 and both subsequent reads to return 404. Expect the
retry to keep version one at generation two, the deleted document's staged
reindex to be cancelled, and one pending cleanup job and matching outbox event.
For the separate Stage 15 retention review, use a disposable stack with
`maintenance` running. After the grace period, expect the cleanup job to reach
`SUCCEEDED`, the source and chunks to disappear, and citation version references
to remain. Repeat the check after another poll. A live document belonging to
another owner must remain unchanged. Inspect counts and statuses only.
Exit the disposable operator shell with `exit 0` to remove its volumes.

### Review document upload

Run the disposable regression harness from the repository root.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -StageVerification -UpgradeFrom014
```

For an interactive review, run the same script with `-ReviewAuth` in place of
those switches. The script rebuilds the backend and starts an isolated stack
at `http://127.0.0.1:18003`. Follow **Review the authentication API** below to
bootstrap and log in as the synthetic administrator. In Swagger at
`http://127.0.0.1:18003/docs`, fetch a fresh CSRF token after login. Under
**documents**, choose a small synthetic text PDF, set `visibility` to
`COMPANY`, and send `X-CSRF-Token` and a fresh `Idempotency-Key`.

The same request can be sent from PowerShell using the `$jar`, `$base`, and
`Get-ReviewCsrf` setup in **Review the authentication API**. Export any short
synthetic text document as a PDF and select it when prompted. Use the
disposable Compose project name from `docker compose ls`.

```powershell
$pdf = (Resolve-Path -LiteralPath (Read-Host 'Path to a small synthetic text PDF')).Path
$key = [guid]::NewGuid().ToString('N')
$csrf = Get-ReviewCsrf
$result = curl.exe -fsS -b $jar.FullName -H "Origin: $base" -H "X-CSRF-Token: $csrf" `
    -H "Idempotency-Key: $key" -F "file=@$pdf;type=application/pdf" `
    -F 'visibility=COMPANY' "$base/api/v1/documents" | ConvertFrom-Json
$result
```

Expect 202, a document `Location` header, and a `PENDING` receipt with a null
active version. Reissue the same command with the same key for an identical
receipt. Change the name while keeping that key to verify 409. Upload a text
file with the PDF MIME type and a new key to verify
`INVALID_PDF_SIGNATURE`. Use a fresh key and the employee session created in
**Review employee management in Swagger** to verify that a company upload
returns 403 and a private upload returns 202 after password change.

Verify the successful receipt inside the disposable project. These queries
project identifiers and lifecycle fields only. They use the bootstrap
database login through the container's local socket.

```powershell
$project = Read-Host 'Disposable contextops-transactions project name'
if ($project -notmatch '^contextops-transactions-[a-f0-9]{12}$') { throw 'Use the disposable review project' }
$documentId = [guid]$result.id
$versionId = [guid]$result.latest_version_id
$sql = @'
SELECT id, tenant_id, owner_user_id, visibility, active_version_id
FROM knowledge.documents WHERE id = :'document_id';
SELECT id, version_number, status, file_size_bytes
FROM knowledge.document_versions WHERE id = :'version_id' AND document_id = :'document_id';
SELECT j.id, j.job_type, j.status, j.queue_name, o.event_type, o.status AS outbox_status
FROM infra.jobs j JOIN infra.outbox_events o ON o.job_id = j.id
WHERE j.resource_id = :'version_id';
SELECT event_type, outcome FROM audit.events WHERE resource_id = :'document_id';
SELECT count(*) AS chunks FROM knowledge.document_chunks WHERE document_id = :'document_id';
'@
$sql | docker exec -i "$project-postgres-1" psql -X -U contextops_admin -d contextops `
    -v ON_ERROR_STOP=1 -v "document_id=$documentId" -v "version_id=$versionId"
$tenant = (curl.exe -fsS -b $jar.FullName "$base/api/v1/auth/me" | ConvertFrom-Json).tenant.id
docker exec "$project-backend-1" test -f "/var/lib/contextops/documents/tenants/$tenant/documents/$documentId/$versionId/source.pdf"
$LASTEXITCODE
```

Expect one initial version, one pending ingestion job, one pending outbox
event, one successful upload audit event, zero chunks, and a file check exit
code of 0. Failed requests should leave these counts unchanged. Run the file
check with the administrator cookie jar used for the successful receipt.
Remove the temporary cookie jar and type `exit 0` in the operator shell to
remove the disposable project and its volumes.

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

Complete database provisioning and Flyway migration below before first startup. With Python 3.12 and uv available, run from the repository root so settings can read the root `.env`. Environment variables override that file. Use a free local port for native startup if the Compose backend is running.

```powershell
uv sync --project apps/backend --locked
uv run --project apps/backend python -m uvicorn contextops.main:app --host 127.0.0.1 --port 8000 --no-access-log --no-proxy-headers --loop asyncio:SelectorEventLoop
```

Settings accept `CONTEXTOPS_ENV` (`local`, `test`, or `production`), uppercase `LOG_LEVEL`, and `READINESS_TIMEOUT_SECONDS` (0.05 to 5, default 1). The backend uses `contextops_app` and `CONTEXTOPS_APP_PASSWORD`. PostgreSQL defaults to `127.0.0.1:5433` and database `contextops`. Set `POSTGRES_HOST`, `POSTGRES_PORT`, or `POSTGRES_DB` to override the address. The native Valkey probe is unavailable by default because Valkey has no host port. Compose supplies `VALKEY_HOST=valkey`, `VALKEY_PORT=6379`, and `POSTGRES_HOST=postgres` with `POSTGRES_PORT=5432`. Use Compose to verify both dependencies together.

The API pool defaults to 5 connections plus 5 overflow. Configure `POSTGRES_POOL_SIZE`, `POSTGRES_MAX_OVERFLOW`, `POSTGRES_POOL_TIMEOUT_SECONDS` (default 5), and `POSTGRES_STATEMENT_TIMEOUT_MS` (default 15000) when needed. Startup creates the pool lazily and shutdown disposes it. Authenticated units of work bind verified tenant and user UUIDs within the transaction. The explicit unscoped path retains database grants and RLS restrictions and is intended for pre-authentication.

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

Open [ContextOps](http://127.0.0.1:5173/). The normal frontend checks the backend session before rendering Overview. Follow the persistent identity setup below before starting Vite.

## Local Docker infrastructure

Start Docker Desktop in Linux container mode. Run these commands from the repository root in PowerShell. Set a local password in `.env` before the first startup. Compose uses that password to initialize PostgreSQL on an empty volume.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Edit .env and replace the local-only placeholder before continuing.
docker compose config --quiet
docker compose up -d --wait postgres valkey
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

After provisioning and starting the backend below, open [Swagger UI](http://127.0.0.1:8000/docs). Expect OpenAPI version metadata for ContextOps API `0.1.0` and an HTTP `404` from `curl.exe -i http://127.0.0.1:8000/nonexistent`. Use the native Vite commands above for the frontend. Ollama runs on the host when needed by later tasks.

### Provision database roles and run Flyway

From the repository root, open the ignored file with `notepad.exe .env`. Keep the existing `POSTGRES_PASSWORD` and add or replace the four `CONTEXTOPS_*_PASSWORD` placeholders shown in `.env.example`. Use a password manager to generate distinct values and paste them directly into the file. Use single-quoted Compose dotenv values for literal characters such as `$` and `#`. Escape an embedded single quote as `\'`. Save the file before running the commands below.

```powershell
docker compose config --quiet
docker compose up -d --wait postgres valkey
docker compose run --rm db-provision
docker compose run --rm flyway info
docker compose run --rm flyway migrate
docker compose run --rm flyway validate
docker compose run --rm flyway info
docker compose run --rm flyway migrate
docker compose up -d --build --wait backend
curl.exe -i http://127.0.0.1:8000/health/ready
```

Check `$LASTEXITCODE` immediately after each command. Expect 0 on success. A nonzero exit means the step failed. Resolve it before continuing. Provisioning works on an initialized volume and creates missing roles in one transaction. Repeating it preserves existing role passwords. Changing `.env` alone does not rotate a password. For explicit local rotation, open an admin session with `docker compose exec postgres psql -X -U contextops_admin -d contextops`, run `\password contextops_app` (substitute the role being rotated), and update the matching `.env` value after PostgreSQL accepts the new password. Run one-shot services again to pick up the new value.

Flyway connects as `contextops_migrator`, with database-level `CREATE` to own the history and application schemas. Compose selects the `db-tools` profile when you explicitly run `db-provision`. On a freshly provisioned database, `docker compose up -d --build --wait backend` starts Flyway after PostgreSQL is healthy. The backend starts only after Flyway exits successfully. Run Flyway explicitly before native backend startup. The backend uses `contextops_app` for its pool and readiness-only `SELECT 1`.

### Ingestion worker

The worker exits without consuming the queue while ingestion is disabled. To
enable it, finish the [local ingestion setup](#enable-local-ingestion) below
before running the worker and dispatcher.

```powershell
docker compose run --rm flyway info
docker compose up -d --build ingestion-worker
docker compose logs --tail 50 ingestion-worker
docker compose stop ingestion-worker
```

When enabled, the worker starts after Flyway succeeds and Valkey is healthy. It runs
as the backend image's non-root user with the private document volume and
`contextops_worker` credentials from `CONTEXTOPS_WORKER_PASSWORD`. The worker
connects to Valkey database 1 on the Compose network with no published port.
Its banner shows one prefork child, the `ingestion` queue and disabled results.
With the default INFO logging, a successful startup reports `ready` and a
normal stop reports `Warm shutdown`.

The worker uses a child-local async loop and a lazy PostgreSQL pool sized 2
plus 1 overflow. The JSON task argument contract is
`{"schema_version": 1, "job_id": "<job UUID>"}`. The ingestion worker
consumes ingestion and reindex jobs. The dispatcher publishes queued work.

To check the effect on an idle local stack, compare the intake job counts
before startup and after shutdown:

```powershell
docker compose exec -T postgres psql -X -U contextops_admin -d contextops -c "SELECT status, count(*) FROM infra.jobs WHERE queue_name = 'ingestion' GROUP BY status ORDER BY status"
```

Expect matching counts when there is no eligible backlog or expired work
and the API and other producers are idle. To test
configuration validation, run
`docker compose run --rm --no-deps -e CONTEXTOPS_WORKER_PASSWORD= ingestion-worker`
and expect a settings error before the worker connects to the broker.

Run the disposable broker probe and Linux backend checks from the repository
root:

```powershell
./tests/integration/verify_database_transactions.ps1 -WorkerVerification
```

Expect Flyway validation, the backend suite, and one successful synthetic
ingestion-routed execution. The probe checks the worker's restricted SQL login,
credential isolation, subscription, and clean shutdown with results disabled.
The harness removes its own Compose containers, images and volumes.

### Ingestion delivery and outbox dispatcher

With all delivery flags disabled, the service checks its PostgreSQL and Valkey
connections, reports `ingestion_dispatch_gated`, and waits for shutdown.
With ingestion enabled, it requires a current worker readiness signal before
claiming outbox rows.
To start it at final review, add a distinct `CONTEXTOPS_DISPATCHER_PASSWORD`
to the local `.env` and rerun role provisioning before applying V019.
Provisioning creates the dispatcher role with login disabled if the password
is absent. Reprovisioning preserves a login's existing password.

```powershell
docker compose run --rm db-provision
docker compose run --rm flyway info
docker compose up -d --build outbox-dispatcher
docker compose logs --tail 50 outbox-dispatcher
docker compose stop outbox-dispatcher
```

Expect the gated startup log and `dispatcher_stopped` on shutdown. The service
uses only the dispatcher credential. The worker and dispatcher publish no
host ports. Use the disposable harness to exercise delivery with synthetic
jobs and real PostgreSQL and Valkey:

```powershell
./tests/integration/verify_database_transactions.ps1 -DeliveryVerification
```

Expect concurrent dispatchers to claim disjoint batches of at most 50. A
failed publication backs off in PostgreSQL. A crash after publication and
before acknowledgment can cause a duplicate message. Duplicate deliveries
produce one job owner, expired claims recover with new fences, and stale
owners cannot update newer attempts. Lost broker messages become eligible
for republication in the same outbox slot. Cancellation fences both
publication and work, and an exhausted reindex leaves the prior READY
version active. The harness checks transaction rollback, role isolation and
clean shutdown, then removes its disposable project.

### Offline PDF parser

The parser extra targets Linux x86-64 with Python 3.12. The verification
image enables `ingestion-parser` with Docling Slim 2.157.0 (MIT), CPU-only
PyTorch 2.15.0 and TorchVision 0.29.2. TableFormer uses Headless OpenCV
4.14.0.94 for image preprocessing. The weights are Heron
`8f39ad3c0b4c58e9c2d2c84a38465abf757272d8` (Apache-2.0) and TableFormer
Accurate `v2.3.0` at `fc0f2d45e2218ea24bce5045f58a389aed16dc23`
(CDLA-Permissive-2.0). The two checkpoints total about 384 MB. Allow 3 GiB of
free disk for the image and weights, and 4 GiB RAM for the test container.

Choose a local model directory and explicitly provision it before running the
disposable test from the repository root:

```powershell
$models = Join-Path $env:LOCALAPPDATA 'ContextOps/pdf-models'
./tests/integration/provision_pdf_parser_models.ps1 -Destination $models
./tests/integration/verify_pdf_parser.ps1 -ModelDirectory $models
```

Provisioning verifies SHA-256 for every artifact. Verification mounts this
directory read-only at `/models` and disables container networking. Expect
ordered headings, paragraphs and lists, one-based page references, and a
table with column headers aligned to their cells. Invalid, encrypted, empty
and image-only inputs fail with typed validation codes. A missing model
directory, resource limit, or timeout reports a typed infrastructure failure.
The timeout and cancellation tests check that the child exits and both
temporary file handles close. The harness removes its container and image.
The chosen model cache is available for repeat verification.

The two-page offline smoke fixture took about 25 seconds and used about
1.25 GiB peak child RSS with two CPU threads. This measures the fixture
only. Larger or more complex PDFs can hit the parser's limits.

### Document chunking

The chunker uses parsed blocks in reading order with a 384-token content
target and up to 48 tokens of overlap within a section. Its embedding input
contains a bounded section and table-header prefix followed by the chunk
content. The 512-token ceiling applies to this exact string including BGE
special tokens. Full section paths and the original one-based page
references are kept separately. The embedding stage consumes the emitted
`embedding_input` string directly.

Run the deterministic fixture checks from `apps/backend`:

```powershell
uv run --locked python -m pytest tests/unit/test_chunking.py
```

The real tokenizer check uses the MIT-licensed BGE-small-en-v1.5
`tokenizer.json` at revision `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`.
For final review, provision it explicitly into a local directory from
the repository root, verify its SHA-256 digest, then mount it read-only
for the network-disabled test:

```powershell
$tokenizer = Join-Path $env:TEMP 'contextops-bge-tokenizer.json'
curl.exe -fL 'https://huggingface.co/BAAI/bge-small-en-v1.5/resolve/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a/tokenizer.json' -o $tokenizer
if ($LASTEXITCODE -ne 0) { throw 'Tokenizer provisioning failed' }
if ((Get-FileHash -LiteralPath $tokenizer -Algorithm SHA256).Hash -ne 'd241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66') {
    throw 'Tokenizer checksum mismatch'
}
docker build --platform linux/amd64 --target parser-development -t contextops-chunker-check ./apps/backend
docker run --rm --network none --mount "type=bind,source=$tokenizer,target=/tokenizer.json,readonly" -e CONTEXTOPS_BGE_TOKENIZER=/tokenizer.json contextops-chunker-check python -m pytest tests/unit/test_chunking.py
docker image rm contextops-chunker-check
```

Expect stable chunks with source coverage and correct page references.
The real tokenizer counts 512 tokens at the model boundary and 513 for
one additional token. Every emitted embedding input fits the model ceiling.
The offline suite also checks Unicode source coverage, nested lists, and
header context across chunks split from an oversized table cell.

### Local BGE embeddings

The CPU adapter uses the MIT-licensed BGE-small-en-v1.5 checkpoint at the
same revision as the tokenizer above. It reuses the parser extra's locked
CPU PyTorch, Transformers, and Tokenizers packages. The model emits
384-dimensional CLS vectors. Document inputs are the exact chunker strings.
Retrieval queries use the instruction from the pinned model card.

From the repository root, provision the pinned files using the verified
`$tokenizer` from the preceding section:

```powershell
$model = Join-Path $env:LOCALAPPDATA 'ContextOps/bge-small-en-v1.5'
New-Item -ItemType Directory -Force $model | Out-Null
$source = 'https://huggingface.co/BAAI/bge-small-en-v1.5/resolve/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a'
Copy-Item -LiteralPath $tokenizer -Destination (Join-Path $model 'tokenizer.json')
foreach ($name in 'config.json', 'model.safetensors') {
    curl.exe -fL "$source/$name" -o (Join-Path $model $name)
    if ($LASTEXITCODE -ne 0) { throw "Could not provision $name" }
}
$hashes = @{
    'tokenizer.json' = 'd241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66'
    'config.json' = '094f8e891b932f2000c92cfc663bac4c62069f5d8af5b5278c4306aef3084750'
    'model.safetensors' = '3c9f31665447c8911517620762200d2245a2518d6e7208acc78cd9db317e21ad'
}
foreach ($name in $hashes.Keys) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $model $name)).Hash -ne $hashes[$name]) {
        throw "BGE checksum mismatch for $name"
    }
}
docker build --platform linux/amd64 --target parser-development -t contextops-bge-check ./apps/backend
if ($LASTEXITCODE -ne 0) { throw 'BGE verification image build failed' }
try {
    docker run --rm --network none --read-only --tmpfs /tmp --memory 4g --cpus 2 --mount "type=bind,source=$model,target=/models,readonly" -e CONTEXTOPS_BGE_MODEL_DIR=/models -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 contextops-bge-check python -m pytest -s -o cache_dir=/tmp/bge-pytest tests/unit/test_bge_embedding.py
    if ($LASTEXITCODE -ne 0) { throw 'BGE smoke test failed' }
} finally {
    docker image rm contextops-bge-check
}
```

Expect ordered finite unit vectors, single-item and batch results that agree
within numerical tolerance, a higher score for the related fixture, and a
typed rejection at 513 tokens. Repeated calls reuse the loaded model. An empty
document batch returns an empty result and blank strings fail validation.

The offline Linux fixture measured a 14.901-second cold load, a 71 ms warm
batch of eight, and 563 MiB peak process RSS with two CPU threads. These
figures apply to the synthetic inputs and verification container.

Construct the adapter in the worker child. Each instance runs one request
at a time off the event loop, with a default batch size of eight and two CPU
threads. Cancellation or a caller timeout stops waiting. An active request
keeps its slot until the CPU work completes.

The parser reads through the private storage port and uses the existing PDF
signature and text preflight. The Docling child uses two CPU threads, a
120-second wall limit, a 180-second CPU limit, 4 GiB address space, and
16 MiB of normalized output. Each document loads the local models lazily and
reuses them across its pages. OCR, remote services, plugins, and runtime
downloads are disabled.

### Enable local ingestion

Provision the Docling artifacts explicitly with the existing script and follow
the tokenizer and BGE checksum steps above with `$model` set to
`Join-Path $root 'bge'`. Set a distinct `CONTEXTOPS_DISPATCHER_PASSWORD`
in `.env` before provisioning the database roles.

```powershell
$root = Join-Path $env:LOCALAPPDATA 'ContextOps/ingestion-models'
./tests/integration/provision_pdf_parser_models.ps1 -Destination (Join-Path $root 'docling')
# Follow the tokenizer and BGE provisioning steps above before continuing.
$env:INGESTION_MODELS_HOST = $root
$env:INGESTION_IMAGE_TARGET = 'ingestion-runtime'
$env:INGESTION_ENABLED = 'true'
docker compose config --quiet
docker compose up -d --wait postgres valkey
docker compose run --rm db-provision
docker compose run --rm flyway info
docker compose run --rm flyway migrate
docker compose run --rm flyway validate
docker compose up -d --build backend ingestion-worker outbox-dispatcher
docker compose logs --tail 60 ingestion-worker outbox-dispatcher
```

The worker verifies both model directories on its read-only mount before
subscribing. The dispatcher checks a short-lived Valkey signal from a configured
worker before claiming outbox rows. A worker that cannot start leaves jobs
pending. Compose limits the worker to two CPUs and 5 GiB.

Open the Knowledge UI or [Swagger UI](http://127.0.0.1:8000/docs) with an
authenticated session. In Swagger, use the same API origin, fetch a fresh
CSRF token after login, and submit `POST /api/v1/documents` with a text PDF,
`visibility=PRIVATE`, and a fresh `Idempotency-Key`. Expect HTTP
202, followed by `PENDING`, `PROCESSING`, and `READY` when polling
`GET /api/v1/documents/{id}`. A fast job can complete between polls. In a local
admin psql session, set `\set doc '<document UUID>'` and check the active version.

```sql
SELECT d.active_version_id, v.status, v.page_count, v.chunk_count,
       v.embedding_model_revision, j.status AS job_status
FROM knowledge.documents d
JOIN knowledge.document_versions v ON v.id = d.active_version_id
JOIN infra.jobs j ON j.resource_id = v.id
WHERE d.id = :'doc';

SELECT c.position, vector_dims(c.embedding)
FROM knowledge.document_chunks c
JOIN knowledge.documents d ON d.active_version_id = c.document_version_id
WHERE d.id = :'doc'
ORDER BY c.position;
```

Expect a successful job, a READY version, and contiguous positions starting
at zero with 384 dimensions. Submit `POST /api/v1/documents/{id}/reindex`
and confirm the previous version stays active until the new one is READY.
Try a signature-valid PDF that fails structural parsing and expect a safe
terminal error. Use `POST /api/v1/documents/{id}/retry` on an eligible failure
and check that positions remain unique. While the private document exists, sign
in as a different employee and expect its detail and download to return HTTP
404. As the owner, delete a document during processing and confirm it
disappears immediately and never activates. Stop the services after the review.

```powershell
docker compose stop outbox-dispatcher ingestion-worker backend
./tests/integration/verify_database_transactions.ps1 -IngestionModels $root
```

The harness creates and removes a disposable PostgreSQL and Valkey project.
With `-IngestionModels` it mounts the approved artifacts read-only and verifies
a real PDF upload with Docling, the pinned tokenizer, and BGE.

### Verify authorized vector retrieval

Reuse the pinned BGE files provisioned above under `$root/bge`. From the
repository root, run the disposable PostgreSQL harness:

```powershell
./tests/integration/verify_database_transactions.ps1 -RetrievalModels $root
```

The offline smoke should rank forklift inspection evidence ahead of astronomy
evidence. The authorization fixtures should return only the caller's eligible
company and private evidence, ordered by cosine similarity with chunk ID as
the tie-breaker. The harness reports cold model load, first query total, warm
query embedding, and scoped SQL time separately. Scores are ranking signals.

For future API wiring, construct one `BgeEmbedding` per serving process after
forking. Supply the explicitly provisioned, read-only model directory and set
`HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`. Await one synthetic
`embed_query` during startup if warm-up is desired. The adapter checks the
files and runs inference off the event loop in a single inference slot. This
task exposes an internal use case, with no HTTP or Swagger operation.

### Verify authorized keyword retrieval

From the repository root, run the disposable PostgreSQL harness:

```powershell
./tests/integration/verify_database_transactions.ps1 -KeywordVerification
```

Expect the phrase `"forklift inspection"` to match adjacent words with English
stemming. A heading match ranks ahead of an equal body match, and ties resolve
by chunk ID. Stop-word and punctuation-only queries return no evidence.
Only accessible active READY versions appear in results. The harness prints
the restricted-role query plan and measured latency for a 5,000-chunk fixture.

### Verify hybrid retrieval

From the repository root, reuse the approved read-only BGE files under
`$root/bge` and run:

```powershell
./tests/integration/verify_database_transactions.ps1 -HybridModels $root
```

Expect forklift evidence to rank first in both branches and receive both
reciprocal-rank contributions once. The harness also checks keyword-only
fallback, deterministic ties, and rejection of revoked or stale evidence.
It reports warm branch and total latency on the two-chunk fixture.

The internal hybrid use case defaults to 30 seconds for the vector branch,
5 seconds for keyword search, and 35 seconds overall, including final
revalidation. These bounds are configurable through `RetrievalDeadlines`.

### Provision and verify the local MiniLM reranker

Provision the Apache-2.0 [MiniLM model](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2/blob/233902d25c440f23af6f7d6e94d2946bac0bee0a/README.md)
explicitly from its pinned revision. The adapter reuses the locked CPU parser
extra and checks the three files before loading.

```powershell
$minilm = Join-Path $env:LOCALAPPDATA 'ContextOps/minilm-233902d'
New-Item -Type Directory -Force $minilm | Out-Null
$source = 'https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2/resolve/233902d25c440f23af6f7d6e94d2946bac0bee0a'
$hashes = @{
    'config.json' = '380e02c93f431831be65d99a4e7e5f67c133985bf2e77d9d4eba46847190bacc'
    'tokenizer.json' = 'd241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66'
    'model.safetensors' = '821d1aa69520101d6e0737f78a042ae25b19e5cb9160701909d10434f4aeb0ae'
}
foreach ($name in $hashes.Keys) {
    $file = Join-Path $minilm $name
    curl.exe --fail --location "$source/$name" --output "$file.part"
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash "$file.part" -Algorithm SHA256).Hash -ne $hashes[$name]) {
        throw "MiniLM artifact verification failed for $name"
    }
    Move-Item -LiteralPath "$file.part" -Destination $file -Force
}
./tests/integration/verify_database_transactions.ps1 -RerankerModels $minilm
docker build --target parser-development -t contextops-minilm-check apps/backend
docker run --rm --network none --cgroupns private --cpus 2 --memory 4g --mount "type=bind,source=$minilm,target=/models,readonly" -e CONTEXTOPS_MINILM_DIR=/models contextops-minilm-check pytest -s tests/unit/test_minilm_reranker.py
docker image rm contextops-minilm-check
```

The pair budget is 512 tokens, including BERT's three special tokens. The
full query must fit with room for at least one passage token. The adapter limits
the heading prefix to 1,024 characters and then to 64 tokens or one quarter
of the passage budget, whichever is smaller. It tokenizes at most 16,384
body characters and keeps the body prefix that fits in the remaining token
budget. Returned evidence retains the original heading and text. MiniLM emits
raw relevance logits.

Create one `MiniLMReranker` per serving process after forking and point it at
the read-only model mount. Call `await reranker.warm_up()` before serving if
the cold load should occur during startup. Warm requests default to batches
of eight with two CPU threads and one inference slot. CPU thread settings are
process-wide in PyTorch. The reranker defaults to a five-second deadline
inside the overall retrieval deadline. A cold request can fall back to RRF while
loading finishes in the occupied slot. Authorization is rechecked after
scoring or fallback, and integrity failures propagate.

### Run the local knowledge search API

Use the existing database and identity setup, including an active employee who
has changed their temporary password. For local HTTP on port 8000, include
`http://127.0.0.1:8000` in `AUTH_ALLOWED_ORIGINS` and follow the local cookie
settings in the identity setup. Follow the [BGE provisioning commands](#local-bge-embeddings)
and, for reranking, the [MiniLM provisioning commands](#provision-and-verify-the-local-minilm-reranker).
Set the paths below to those dedicated model directories. The API verifies their
pinned hashes on startup.

```powershell
$bge = 'C:\models\bge'
$minilm = 'C:\models\minilm'
# BGE revision 5c38ec7c405ec4b44b94cc5a9bb96e735b38267a
Get-Item "$bge\config.json", "$bge\tokenizer.json", "$bge\model.safetensors"
# MiniLM revision 233902d25c440f23af6f7d6e94d2946bac0bee0a (optional)
Get-Item "$minilm\config.json", "$minilm\tokenizer.json", "$minilm\model.safetensors"
$env:RETRIEVAL_BGE_MODELS_HOST = $bge
$env:RETRIEVAL_MINILM_MODELS_HOST = $minilm
$env:RETRIEVAL_RERANK_ENABLED = 'true' # Set false and omit the MiniLM path for hybrid search only.
docker compose -f compose.yaml -f compose.retrieval.yaml config --quiet
docker compose -f compose.yaml -f compose.retrieval.yaml up -d --build backend
```

The override limits the backend to 2 CPUs and 4 GiB. Each API process loads
its own model instances at startup and reuses them across requests. The default
warm-up deadline is 60 seconds. Shutdown drains native work already in progress.
Readiness keeps its existing infrastructure checks after startup. The BGE
tokenizer is required even for keyword search. Missing BGE weights or unavailable
vector inference can serve keyword evidence with a warning. If enabled and
unavailable, MiniLM produces a warning and preserves the fused ranking. A
checksum mismatch or warm-up timeout fails startup. The runtime uses read-only
mounts and never downloads models.

Sign in using the [identity workflow](#review-the-authentication-api), obtain the
CSRF token from `GET /api/v1/auth/csrf`, and send it as `X-CSRF-Token` with the
session cookie from the configured origin. Use Swagger at
`http://127.0.0.1:8000/docs` and submit `POST /api/v1/knowledge/search` with an
indexed, authorized document matching the query.

```json
{"query":"forklift inspection","top_k":5,"filters":{"visibility":"COMPANY"}}
```

Expect `200` with ranked chunks, document and version IDs, section paths, page
references where available, retrieval mode and warnings. Ranking scores are
ordering signals. `top_k` caps the returned chunks, including adjacent chunks.
The 4,000-token evidence budget and access checks can reduce the count, including
to zero. The route allows 30 requests per user per minute and has a 120-second
deadline. Expect `401` without a session, `403` with missing CSRF or a mandatory
password change, and `422` with `top_k: 21` or an over-limit query. Filter to a
colleague's private or deleted document ID and expect an empty result.

For a synthetic document, use the existing [database review connection](#verify-database-authorization)
to compare a returned `document_version_id` with the active pointer. Replace the
UUID below with the returned `document_id`. Expect the active version to be
`READY` and `deleted_at` to be null. After a successful reindex, the next search
should return the new active version. After a failed reindex, it should still
return the previous active version.

```sql
SELECT d.active_version_id, d.deleted_at, v.status
FROM knowledge.documents AS d
JOIN knowledge.document_versions AS v
  ON (v.tenant_id, v.document_id, v.id) = (d.tenant_id, d.id, d.active_version_id)
WHERE d.id = '00000000-0000-0000-0000-000000000000';
```

For the disposable offline smoke, stage copies of the approved files and create
the negative fixtures in a temporary directory. The harness mounts it read-only
and isolates inference from external networks.

```powershell
$root = Join-Path $env:TEMP ('contextops-search-' + [guid]::NewGuid())
foreach ($name in 'bge','minilm','tokenizer-only','missing','corrupt') {
    New-Item -ItemType Directory -Path (Join-Path $root $name) -Force | Out-Null
}
Copy-Item "$bge\config.json", "$bge\tokenizer.json", "$bge\model.safetensors" "$root\bge"
Copy-Item "$minilm\config.json", "$minilm\tokenizer.json", "$minilm\model.safetensors" "$root\minilm"
Copy-Item "$bge\tokenizer.json" "$root\tokenizer-only"
Copy-Item "$bge\tokenizer.json" "$root\corrupt"
Set-Content "$root\corrupt\model.safetensors" 'invalid smoke fixture'
./tests/integration/verify_database_transactions.ps1 -SearchModels $root
```

Expect the forklift chunk to rank first, one load per model, keyword-only
evidence with both degradation warnings in the missing-model fixture, and
startup rejection for a missing BGE tokenizer or corrupt artifacts from either
model. The harness reports startup duration, repeated warm HTTP latency, and
container peak memory. During operator review with synthetic data, verify the
optional reranker fallback by using the empty directory from the fixture above.

```powershell
$env:RETRIEVAL_RERANK_ENABLED = 'true'
$env:RETRIEVAL_MINILM_MODELS_HOST = (Join-Path $root 'missing')
docker compose -f compose.yaml -f compose.retrieval.yaml up -d --force-recreate backend
# Repeat the authenticated search in Swagger.
$env:RETRIEVAL_MINILM_MODELS_HOST = $minilm
docker compose -f compose.yaml -f compose.retrieval.yaml up -d --force-recreate backend
```

While the empty directory is mounted, expect a successful hybrid search with
`reranked: false` and `RERANKER_UNAVAILABLE`. After restoring the approved
MiniLM files, expect reranking with no reranker warning.

### Reproduce the Stage 06 retrieval evaluation

Reuse the read-only fixture root from the preceding smoke instructions. The
following runs a cold build of the actual retrieval target, then exercises the
deployment image and benchmarks the API on a disposable internal network. Run
the benchmark without competing inference workloads.

```powershell
docker compose -p contextops-stage0607-build -f compose.yaml -f compose.retrieval.yaml build --no-cache backend
./tests/integration/verify_database_transactions.ps1 -SearchModels $root -RetrievalEvaluation -RetrievalImage 'contextops-stage0607-build-backend:latest'
./tests/integration/verify_database_transactions.ps1 -SecurityOnly -UpgradeFrom014
docker image rm 'contextops-stage0607-build-backend:latest'
```

The [Stage 06 evaluation report](docs/RETRIEVAL_EVALUATION.md) describes the
judgments, metrics, query plans, and limits of the measurements.

### Verify bounded evidence assembly

With the approved BGE tokenizer provisioned at `$root/bge/tokenizer.json`, run
the disposable verification from the repository root:

```powershell
./tests/integration/verify_database_transactions.ps1 -EvidenceModels $root
```

Expect the strongest anchor first, with a preference for a distinct known
section within one rank. The default selects up to five anchors and fills up
to eight total chunks with authorized adjacent positions from the same active,
READY version. Anchor evidence appears before neighbors. Neighbors have their
own stable citation labels and carry their anchor's ID.

The default budget is 4,000 estimated BGE tokens, including special tokens
and the exact serialized evidence labels and metadata. Whole chunks that do
not fit are skipped. An empty result uses an empty serialized payload. BGE
counts are provisional because the future generation tokenizer may differ.
The current database has no exact source offsets, so overlapping text is
preserved unless a trusted projection supplies a fully covered source span.

Expect stale chunks and dependent neighbors to be excluded during final
revalidation, unknown page references to remain empty, and every returned
chunk to have a unique citation label. The assembler has a configurable
five-second deadline and runs tokenizer work outside database transactions.

The packaged pgvector extension requires a superuser. The bootstrap command installs it idempotently in `public` and grants the migrator schema usage to resolve `public.vector`. V001 verifies that placement and creates the application schemas. V002–V006 create the identity, knowledge, agent, integrations, and actions tables. Rerun provisioning before V003 on a database already at V002. Expect validation to succeed and the second migrate to report the schema is up to date. Readiness should return HTTP 200 with both dependencies up when the backend and Valkey are running.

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

Expect all four provisioned logins to lack the elevated flags in the first query. All runtime roles should have `can_connect`. After V014, app and worker should also have `can_use_public` for the scoped vector functions. All remaining privileges in the second query should be false. Expect vector 0.8.7 on a fresh instance, eight application schemas owned by `contextops_migrator`, three identity tables, fourteen successful versioned migrations, and zero rows in the identity tables before seeding.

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

As `contextops_app`, run `SELECT * FROM identity.users;` separately and expect permission denied because the password hash column is restricted.

Run the rollback-only identity constraint checks from PowerShell after migrating.

```powershell
Get-Content -Raw tests/integration/verify_identity_migrations.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops
```

Expect exit 0 and a final `ROLLBACK`. The checks use synthetic rows to exercise valid inserts, duplicate values, invalid role and status values, and tenant ownership.

### Verify the knowledge migration

```powershell
Get-Content -Raw tests/integration/verify_knowledge_migration.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops
```

Expect exit 0 and a final `ROLLBACK`. In DBeaver as `contextops_admin`, check the three tables, the vector dimension, and the generated search vector.

```sql
SELECT table_name FROM information_schema.tables
WHERE table_schema = 'knowledge' ORDER BY table_name;

SELECT attname, format_type(atttypid, atttypmod), attgenerated
FROM pg_attribute
WHERE attrelid = 'knowledge.document_chunks'::regclass
  AND attname IN ('embedding', 'search_vector');

SELECT count(*) FROM knowledge.documents;
SELECT count(*) FROM knowledge.document_versions;
SELECT count(*) FROM knowledge.document_chunks;
```

Expect `vector(384)` and a stored generated `tsvector` (`attgenerated = 's'`). On a database with no uploaded documents, expect all three counts to be zero. As `contextops_app` after V014, expect `SELECT * FROM knowledge.documents;` to return no rows without trusted context. V010 adds the circular foreign key from the active-version pointer to its document's version. V011 owns secondary indexes.

### Verify the agent migration

```powershell
Get-Content -Raw tests/integration/verify_agent_migration.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops

((Get-Content -Raw tests/integration/verify_agent_concurrency.sh) -replace "`r", "") |
    docker compose exec -T postgres sh -s
```

Expect both commands to exit 0. The SQL suite ends with `ROLLBACK`. The concurrency probe uses two transactions and reports that the competing insert waited and that a retry succeeded after the holder rolled back. The probe temporarily disables foreign-key triggers only inside those rollback-only transactions to isolate the unique index. The SQL suite checks the foreign keys with triggers enabled.

In DBeaver as `contextops_admin`, check the five base tables and the active execution index.

```sql
SELECT table_name FROM information_schema.tables
WHERE table_schema = 'agent' AND table_type = 'BASE TABLE' ORDER BY table_name;

SELECT (SELECT count(*) FROM agent.conversations) AS conversations,
       (SELECT count(*) FROM agent.messages) AS messages,
       (SELECT count(*) FROM agent.message_citations) AS citations,
       (SELECT count(*) FROM agent.executions) AS executions,
       (SELECT count(*) FROM agent.execution_events) AS events;

SELECT indexdef FROM pg_indexes
WHERE schemaname = 'agent' AND indexname = 'uq_executions_active_conversation';
```

Expect five tables, zero rows in each on a fresh database, and a partial unique index covering `QUEUED`, `RUNNING`, `AWAITING_APPROVAL`, and `AWAITING_ACTION`. As `contextops_app` after V014, expect `SELECT * FROM agent.conversations;` to return no rows without trusted context. V010 adds the circular message-to-execution foreign key on `(tenant_id, user_id, conversation_id, execution_id)` and constraints from tables introduced by later migrations.

### Verify integrations and actions migrations

```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
docker compose run --rm flyway migrate

Get-Content -Raw tests/integration/verify_integrations_migration.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops
Get-Content -Raw tests/integration/verify_actions_migration.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops
curl.exe -i http://127.0.0.1:8000/health/ready
```

After the approved migration, expect Flyway to show V001–V006 as successful, and repeat migrate to report no migration necessary. Both SQL suites should exit 0 and end with `ROLLBACK`. In DBeaver as `contextops_admin`, expect four tables each in `integrations` and `actions`, with zero rows in all eight tables on a fresh database.

```sql
SELECT table_schema, table_name FROM information_schema.tables
WHERE table_schema IN ('integrations', 'actions') AND table_type = 'BASE TABLE'
ORDER BY table_schema, table_name;

SELECT count(*) FROM integrations.connections;
SELECT count(*) FROM integrations.credentials;
SELECT count(*) FROM integrations.oauth_states;
SELECT count(*) FROM integrations.mcp_execution_grants;
SELECT count(*) FROM actions.actions;
SELECT count(*) FROM actions.action_versions;
SELECT count(*) FROM actions.action_approvals;
SELECT count(*) FROM actions.action_attempts;
```

As `contextops_app` after V014, run `SELECT * FROM integrations.credentials;` and `SELECT * FROM actions.actions;` separately. Expect zero rows without trusted context and HTTP 200 from the readiness command above. The deferred foreign keys and application responsibilities are listed in the [database design](docs/DATABASE.md#6-actions-4-tables).

### Verify infrastructure, audit, and checkpoint migrations

```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
docker compose run --rm flyway migrate

Get-Content -Raw tests/integration/verify_infra_audit_migrations.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops
Get-Content -Raw tests/integration/verify_checkpoints_migration.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops
curl.exe -i http://127.0.0.1:8000/health/ready
```

After approval and migration, expect V001–V009 to show success, repeat migrate to be a no-op, both SQL suites to exit 0 and end with `ROLLBACK`, and readiness to return HTTP 200.

```sql
SELECT table_schema, table_name FROM information_schema.tables
WHERE table_schema IN ('infra', 'audit', 'checkpoints') AND table_type = 'BASE TABLE'
ORDER BY table_schema, table_name;

SELECT count(*) FROM infra.jobs;
SELECT count(*) FROM infra.outbox_events;
SELECT count(*) FROM audit.events;
SELECT v FROM checkpoints.checkpoint_migrations ORDER BY v;
```

Expect zero rows in the three business tables and bookkeeping versions 0–9. The checkpoint schema contains `checkpoint_migrations`, `checkpoints`, `checkpoint_blobs`, and `checkpoint_writes` for the pinned PostgreSQL saver version 3.2.1. As `contextops_app` after V014, expect `SELECT * FROM infra.jobs;` to return no rows without trusted context and `SELECT * FROM audit.events;` to be denied. The [package round-trip probe](tests/integration/verify_checkpoint_package.py) runs against a disposable database using the pinned package and does not run saver setup.

### Verify cross-table constraints and indexes

```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
docker compose run --rm flyway migrate
Get-Content -Raw tests/integration/verify_constraints_and_indexes.sql |
    docker compose exec -T postgres psql -X -U contextops_admin -d contextops
curl.exe -i http://127.0.0.1:8000/health/ready
```

After the approved migration, expect V001–V011 to show success, repeat migrate to be a no-op, the SQL suite to exit 0 with `ROLLBACK`, and readiness to return HTTP 200.

```sql
SELECT conrelid::regclass AS table_name, conname, condeferrable, condeferred, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conname IN ('fk_documents_active_version', 'fk_messages_execution',
                  'fk_actions_current_version', 'fk_mcp_execution_grants_action')
ORDER BY 1, 2;

SELECT schemaname, tablename, indexname, indexdef
FROM pg_indexes
WHERE schemaname IN ('identity', 'knowledge', 'agent', 'integrations', 'actions', 'infra', 'audit')
ORDER BY 1, 2, 3;
```

Expect the action current-version foreign key to be initially deferred. The three optional references are checked immediately when set. Clear optional pointers before deleting their referenced rows. The knowledge search index uses GIN on `search_vector`. The SQL suite forces the deferred check and inspects index keys, sort order, methods, and predicates.

### Verify database authorization

From the repository root, run the real-login harness. It provisions a fresh Compose database on a private network with no published ports, uses synthetic credentials, and removes the disposable project and its database volume on exit.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_security.ps1
```

Expect exit 0 and passing app, worker, and maintenance probes. The harness also runs the older SQL suites and concurrency probe. Its shared synthetic fixtures live only in the disposable database. Mutating authorization tests roll back.

After an approved local upgrade, run the following from the repository root. Rerun provisioning first to create the non-login function owners and set the pgvector privileges required by V014.

```powershell
docker compose run --rm db-provision
docker compose run --rm flyway migrate
docker compose run --rm flyway validate
docker compose run --rm flyway info
docker compose run --rm flyway migrate
curl.exe -i http://127.0.0.1:8000/health/ready
```

Expect V001–V014 to show success, a no-op repeat migrate, and HTTP 200. In DBeaver, connect as `contextops_admin` to `127.0.0.1:5433` and inspect the catalog.

```sql
SELECT n.nspname, c.relname, c.relrowsecurity, c.relforcerowsecurity
FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname IN ('identity','knowledge','agent','integrations','actions','infra','audit','checkpoints')
  AND c.relkind = 'r' ORDER BY 1, 2;

SELECT schemaname, tablename, policyname, roles, cmd, qual, with_check
FROM pg_policies ORDER BY 1, 2, 3;

SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb
FROM pg_roles WHERE rolname IN ('contextops_app','contextops_worker','contextops_maintenance');

SELECT grantee, table_schema, table_name, privilege_type
FROM information_schema.role_table_grants
WHERE grantee IN ('contextops_app','contextops_worker','contextops_maintenance')
ORDER BY 1, 2, 3, 4;

SELECT grantee, table_schema, table_name, column_name, privilege_type
FROM information_schema.role_column_grants
WHERE grantee IN ('contextops_app','contextops_worker','contextops_maintenance')
ORDER BY 1, 2, 3, 4, 5;
```

Expect both RLS flags on the 25 protected tables. The checkpoint migration bookkeeping table is outside RLS and has no runtime grants. Expect no elevated flags for the three runtime logins. Connect in a separate DBeaver session as `contextops_app` with its local password. Run these statements individually without setting authorization context.

```sql
SELECT identity.current_user_id();
SELECT count(*) FROM knowledge.documents;
SELECT count(*) FROM integrations.credentials;
SELECT password_hash FROM identity.users;
SELECT * FROM checkpoints.checkpoints;
UPDATE audit.events SET metadata = '{}'::jsonb WHERE false;
```

Expect a null user ID, zero documents, zero credential rows, and permission denied for each of the last three statements. Trusted backend code sets the identity GUCs transaction-locally after verification. The GUCs do not independently authenticate SQL issued by a trusted database login.

### Verify Stage 02

From the repository root, with Docker Desktop in Linux container mode and registry and PyPI access for builds and the pinned checkpoint probe, run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -StageVerification
```

Expect exit 0. The disposable project runs bootstrap, all available migrations, Flyway validation and repeat migration, the eight SQL suites, real-login security checks, both agent contention scenarios, the pinned synchronous checkpoint saver, and the backend test and static checks. Expect the rollback scenario to permit a retry and the commit scenario to report SQLSTATE `23505` from the active-execution index. A terminal execution permits a new execution. The harness forces a Flyway validation failure and checks that the backend stays stopped, then restores the valid configuration and checks successful startup. It also verifies backend role isolation and readiness recovery through a disposable PostgreSQL outage, and removes its own database volume when it finishes.

For the existing local stack, check Flyway info first. Run the repeat migrate check only when there are no pending migrations or you have approved applying them.

```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
docker compose run --rm flyway migrate
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
git diff --check
git check-ignore .env
git ls-files .env
```

Use the catalog, table counts, checkpoint bookkeeping, and backend-login queries in the surrounding sections. Expect 25 forced-RLS tables through V016, 26 at V017, and 27 at V018. Expect 77 policies at V014, 84 at V015, 85 at V016, 87 at V017, or 92 at V018, checkpoint versions 0–9, and only `contextops_app` for the backend pool. As `contextops_app` without context, `SELECT count(*) FROM knowledge.documents;` and `SELECT count(*) FROM agent.conversations;` each return zero. Checkpoint access remains denied. Test outages only in the disposable project for this stage check.

### Verify the restricted database runtime

On a database already at V014, recreate the backend with the existing application password in `.env`.

```powershell
docker compose run --rm flyway validate
docker compose run --rm flyway info
docker compose up -d --build --force-recreate --wait backend
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
```

Expect V001–V014 successful with no pending migrations and HTTP 200 from both endpoints. In DBeaver as `contextops_admin`, run the following after calling readiness.

```sql
SELECT DISTINCT usename
FROM pg_stat_activity
WHERE application_name = 'contextops-api' AND backend_type = 'client backend';
```

Expect only `contextops_app`. Use the authorization queries above in a separate DBeaver connection as `contextops_app` to confirm that protected reads without context return zero rows and that restricted columns and tables are denied.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1
```

Expect the integration suite to pass commit, exception and cancellation rollback, physical connection reuse, concurrent transaction, role restriction, and engine disposal checks. The harness also checks readiness through a real PostgreSQL stop and restart without restarting the backend. It uses synthetic fixtures in a randomly named disposable Compose project and removes only that project's volume.

For a manual local outage check, stop PostgreSQL temporarily and then restart it, keeping the existing volume.

```powershell
docker compose stop postgres
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
docker compose up -d --wait postgres
curl.exe -i http://127.0.0.1:8000/health/ready
git diff --check
git check-ignore .env
git ls-files .env
```

Expect liveness 200 and readiness 503 during the outage, then readiness 200 after PostgreSQL returns. Before and after verification, business table counts and checkpoint bookkeeping should match. The Git commands should report no diff errors, identify `.env` as ignored, and show no tracked `.env`.

For example, capture these counts and bookkeeping versions in DBeaver as `contextops_admin` before and after the runtime cutover.

```sql
SELECT (SELECT count(*) FROM identity.users) AS users,
       (SELECT count(*) FROM knowledge.documents) AS documents,
       (SELECT count(*) FROM agent.conversations) AS conversations,
       (SELECT count(*) FROM actions.actions) AS actions;
SELECT array_agg(v ORDER BY v) FROM checkpoints.checkpoint_migrations;
```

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

### Bootstrap the first administrator

Verify the workflow against an empty disposable PostgreSQL database before
initializing a persistent database. From a PowerShell terminal at the repository root, run the review workflow.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -ReviewBootstrap
```

The script opens a container shell connected only to the disposable database.
Run `contextops bootstrap-admin` in that shell. Enter a company name, slug,
administrator email and name, then enter and confirm a synthetic password of
15–128 characters. Password entry is hidden and preserves spaces. Expect
`Company and administrator created.` on the first valid run. Repeat the command
with the same details, then with different details. Both repeats should report
`Already initialized. Existing account unchanged.` A short password or
mismatched confirmation exits with code 2 before writing. Type `exit 0` when
finished. The harness prints the non-secret tenant and user fields, then removes
the disposable database. Expect one active tenant and one active administrator
in that tenant, with `must_change_password` false.

For an explicitly approved initialization of the persistent local development
database, first confirm that Flyway has applied V001–V014 and that the
maintenance role has been provisioned. Run either operator command below from
the repository root. The native command defaults to `127.0.0.1:5433/contextops`.

```powershell
uv run --project apps/backend --locked contextops bootstrap-admin
```

If Windows Application Control blocks the generated console launcher, invoke
the same CLI as a Python module.

```powershell
uv run --project apps/backend --locked python -m contextops.cli bootstrap-admin
```

With Compose, the operator container connects to the running PostgreSQL service
on the project's internal network.

```powershell
docker compose --profile dev build backend-dev
docker compose --profile dev run --rm --no-deps -e POSTGRES_HOST=postgres -e POSTGRES_PORT=5432 backend-dev contextops bootstrap-admin
```

The command prompts for the maintenance database password separately. An
operator process may supply `CONTEXTOPS_MAINTENANCE_PASSWORD` through its
environment. The Compose operator command above uses the hidden prompt.
Administrator passwords are entered at the terminal. The API continues to
connect as `contextops_app`.

The following command runs the automated regression and real-login bootstrap tests.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -StageVerification
```

Expect a passing bootstrap probe before the existing security fixtures are
seeded. It checks rollback, concurrent initialization, idempotency, stored hash
verification and the app role's denied access to the bootstrap function and
password hash column.

### Review the authentication API

From the repository root, start a disposable stack and an interactive operator
shell. It uses loopback port 18003 and a new database volume.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -ReviewAuth
```

Inside the operator shell, run `contextops bootstrap-admin`. Use the company slug
`auth-review`, email `review-admin@example.invalid`, and password
`disposable password one`. Use any company and administrator names. Keep this
shell open while running the API checks from a second PowerShell terminal.
The passwords below are for this disposable fixture.

```powershell
$base = 'http://127.0.0.1:18003'
$auth = "$base/api/v1/auth"
$jar = New-TemporaryFile
$email = 'review-admin@example.invalid'
$old = 'disposable password one'
$new = 'disposable password two'
function Get-ReviewCsrf {
    (curl.exe -fsS -b $jar.FullName -c $jar.FullName "$auth/csrf" | ConvertFrom-Json).csrf_token
}
function Send-ReviewLogin([string]$password) {
    $csrf = Get-ReviewCsrf
    @{email=$email; password=$password} | ConvertTo-Json -Compress |
        curl.exe -si -b $jar.FullName -c $jar.FullName -H "Origin: $base" -H "X-CSRF-Token: $csrf" -H 'Content-Type: application/json' --data-binary '@-' "$auth/login"
}
try {
    curl.exe -si "$base/health/ready"
    curl.exe -si "$auth/me"
    Send-ReviewLogin 'incorrect disposable password'
    Send-ReviewLogin $old
    curl.exe -si -b $jar.FullName "$auth/me"
    curl.exe -si -X POST -b $jar.FullName -H "Origin: $base" "$auth/logout"
    $csrf = Get-ReviewCsrf
    curl.exe -si -X POST -b $jar.FullName -H 'Origin: http://untrusted.invalid' -H "X-CSRF-Token: $csrf" "$auth/logout"
    # Keep the original cookie jar temporarily to prove the server revoked it.
    curl.exe -si -X POST -b $jar.FullName -H "Origin: $base" -H "X-CSRF-Token: $csrf" "$auth/logout"
    curl.exe -si -b $jar.FullName "$auth/me"
    Send-ReviewLogin $old
    $csrf = Get-ReviewCsrf
    @{current_password=$old; new_password=$new} | ConvertTo-Json -Compress |
        curl.exe -si -b $jar.FullName -H "Origin: $base" -H "X-CSRF-Token: $csrf" -H 'Content-Type: application/json' --data-binary '@-' "$auth/change-password"
    curl.exe -si -b $jar.FullName "$auth/me"
    Send-ReviewLogin $old
    Send-ReviewLogin $new
} finally {
    Remove-Item -LiteralPath $jar.FullName
}
```

Expect readiness 200, anonymous me 401, wrong-password login 401 with
`INVALID_CREDENTIALS`, valid login and me 200, missing CSRF and foreign origin
403, logout 204, and old-cookie me 401. Password change returns 204, the prior
session and password return 401, and the new password returns 200. This sequence
uses five login attempts. Wait 60 seconds before retrying if you receive 429.
Type `exit 0` in the operator shell to remove the disposable services and volume.

The automated integration fixture tests mandatory password change against an
authenticated dependency that protects application routes. It also checks idle
and absolute expiry, session touch throttling, concurrent password changes,
cross-tenant isolation, and Valkey rate limiting and outage behavior.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -StageVerification
```

For persistent local development, initialize the administrator only after
explicit operator approval using the native or Compose bootstrap command above.
Set `AUTH_TENANT_SLUG` to the bootstrap slug, `AUTH_CSRF_SECRET` to a randomly
generated secret of at least 32 bytes, and `AUTH_ALLOWED_ORIGINS` to a JSON array
of exact browser origins. For example, a local browser app at
`http://127.0.0.1:5173` uses `AUTH_ALLOWED_ORIGINS=["http://127.0.0.1:5173"]`.
Set `AUTH_ALLOW_INSECURE_COOKIE=true` only for local HTTP. Keep Secure cookies
enabled for HTTPS. The runtime ignores forwarded client-IP headers by default.

### Review employee management in Swagger

Start the disposable stack from the repository root. Its loopback API listens
on port 18003 and uses a separate database volume.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -ReviewAuth
```

Inside the operator shell run `contextops bootstrap-admin`. Use company slug
`auth-review`, synthetic administrator email `review-admin@example.invalid`,
and synthetic password `disposable password one`. Leave the shell running
and open `http://127.0.0.1:18003/docs` in a browser. At this same origin the
browser sends the HttpOnly session cookie and adds the Origin header to
unsafe requests. Use **Try it out** and paste the current token into the
`X-CSRF-Token` header field on each mutation. Fetch the token again after
login, logout, and password change.

| Swagger operation | Input and expected result |
|---|---|
| GET `/api/v1/auth/csrf` | 200 with `csrf_token`. The browser receives the CSRF cookie. |
| POST `/api/v1/auth/login` | Use `{"email":"review-admin@example.invalid","password":"disposable password one"}` and the CSRF header. Expect 200 with `user`, `tenant`, and `session_expires_at`. Incorrect credentials return 401. |
| GET `/api/v1/auth/me` | Expect 200 with the same response shape. An anonymous request returns 401. |
| POST `/api/v1/employees` | Use `{"email":"review-employee@example.invalid","full_name":"Review Employee","role":"EMPLOYEE"}`. Expect 201 with `employee`, `temporary_password`, and `expires_at`. Save the synthetic password only for the active review. A duplicate email returns 409. |
| GET `/api/v1/employees` | Try `q=review`, `status=ACTIVE`, and `limit=1`. Expect 200 with `items`, `next_cursor` and `has_more`. For the next page keep the filters and pass the cursor. |
| GET `/api/v1/employees/{employee_id}` | Use the employee ID from create. Expect 200 with the employee profile. A missing or inaccessible ID returns 404. |
| PATCH `/api/v1/employees/{employee_id}/role` | Use `{"role":"ADMIN"}`. Expect 200 with the updated role. Use `{"role":"EMPLOYEE"}` to return the synthetic target to employee status. |
| POST `/api/v1/employees/{employee_id}/reset-password` | Expect 200 with a new one-time temporary password and 24-hour expiry. Previously issued sessions are revoked. |
| POST `/api/v1/employees/{employee_id}/deactivate` | Expect 200 with `status=INACTIVE`. Old sessions are revoked. |
| POST `/api/v1/employees/{employee_id}/reactivate` | Expect 200 with `status=ACTIVE`. Old sessions stay revoked. |
| POST `/api/v1/auth/change-password` | In a separate browser profile, log in as the synthetic employee using the latest temporary password. Expect employee endpoints to return 403 until password change. Submit `current_password` and a new synthetic password of 15–128 characters. Expect 204 and fresh login required. |
| POST `/api/v1/auth/logout` | Expect 204. Subsequent `me` returns 401. |

Mutations with missing or invalid CSRF or a disallowed Origin return 403.
Self-demotion, self-deactivation, and admin self-reset are forbidden. Removing
the final active administrator returns 409 with `LAST_ACTIVE_ADMIN`.
The browser must use the same host and port for Swagger and the API.

If Swagger cannot supply the token in your browser, the cookie-jar commands in
the preceding section set the Origin and token explicitly. Run the setup and
function definitions there, then run `Send-ReviewLogin $old`. Keep the jar
while using this helper for the employee workflow.

```powershell
$directory = "$base/api/v1/employees"
function Send-EmployeeMutation([string]$method, [string]$url, [hashtable]$body) {
    $csrf = Get-ReviewCsrf
    $argsForCurl = @('-fsS','-X',$method,'-b',$jar.FullName,'-H',"Origin: $base",
                    '-H',"X-CSRF-Token: $csrf")
    if ($null -eq $body) {
        curl.exe @argsForCurl $url
    } else {
        $body | ConvertTo-Json -Compress |
            curl.exe @argsForCurl -H 'Content-Type: application/json' --data-binary '@-' $url
    }
}
$record = Send-EmployeeMutation POST $directory @{
    email='review-curl@example.invalid'; full_name='Review Curl'; role='EMPLOYEE'
} | ConvertFrom-Json
$id = $record.employee.id
curl.exe -fsS -b $jar.FullName "${directory}?q=review&limit=1"
curl.exe -fsS -b $jar.FullName "$directory/$id"
Send-EmployeeMutation PATCH "$directory/$id/role" @{role='ADMIN'}
$reset = Send-EmployeeMutation POST "$directory/$id/reset-password" | ConvertFrom-Json
Send-EmployeeMutation POST "$directory/$id/deactivate"
Send-EmployeeMutation POST "$directory/$id/reactivate"
```

Treat create and reset response bodies as secrets during review. Discard the
temporary credentials and cookie jar when finished. Type `exit 0` in the
disposable operator shell to remove the stack and database volume.

For a persistent local stack, configure the authentication variables described
above and bootstrap only with explicit operator approval and the documented
native or Compose command. After approving and applying the local V015
migration, verify Flyway history and readiness.

```powershell
docker compose run --rm flyway info
docker compose run --rm flyway validate
curl.exe -i http://127.0.0.1:8000/health/ready
git diff --check
git status --short
```

Expect V001–V015 successful with no pending migrations and readiness HTTP 200.
As an authorized database operator in DBeaver, use non-secret projections
and replace the synthetic email as appropriate.

```sql
SELECT tenant_id, id, email, role, status, must_change_password,
       temporary_password_expires_at, deactivated_at
FROM identity.users
WHERE email = 'review-employee@example.invalid';

SELECT s.user_id, count(*) AS sessions,
       count(*) FILTER (WHERE s.revoked_at IS NOT NULL) AS revoked
FROM identity.sessions AS s
JOIN identity.users AS u ON (u.tenant_id, u.id) = (s.tenant_id, s.user_id)
WHERE u.email = 'review-employee@example.invalid'
GROUP BY s.user_id;

SELECT event_type, outcome, created_at
FROM audit.events
WHERE resource_type = 'employee'
  AND resource_id IN (SELECT id FROM identity.users
                      WHERE email = 'review-employee@example.invalid')
ORDER BY created_at DESC;
```

The following commands verify a fresh database at the current schema and an upgrade preserving
a synthetic V014 identity fixture. Both projects use disposable resources.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -StageVerification
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -SecurityOnly -UpgradeFrom014
```

### Review the identity frontend with test fixtures

Start the separate browser fixture from `apps/web` for synthetic flows.

```powershell
npm run dev -- --config tests/browser/vite.config.ts
```

The fixture listens on `http://127.0.0.1:5174` and keeps synthetic session and
directory state in memory for the current page. It runs with a separate Vite
configuration. The normal dev server denies access to the fixture files, and
the production bundle excludes them.

| Open in the fixture | Expected behavior |
|---|---|
| `http://127.0.0.1:5174/admin/employees?as=admin` | Employees navigation and directory are available. |
| `http://127.0.0.1:5174/admin/employees?as=employee` | The directory is denied and the Employees navigation link is absent. |
| `http://127.0.0.1:5174/overview?as=mandatory` | Redirects to `/change-password` with the app shell hidden. |
| `http://127.0.0.1:5174/login` | Sign in with `admin@example.invalid`, `employee@example.invalid`, or `mandatory@example.invalid` and the synthetic password `contextops fixture password`. |

In the admin fixture, use **Next** and **Previous**, then filter by name, role,
or status. Try **Morgan** to find Morgan Lee. Open a row with **View** to change
its role, reset its password, deactivate it, or reactivate it. Confirm each
operation and check the refreshed directory. Use **Add employee** to create a
synthetic account. Reusing `employee@example.invalid` shows the duplicate email
error. Close the create or reset result dialog and verify the temporary password
disappears. Copying a password is an explicit clipboard action.

In the mandatory-change fixture, use the synthetic password as the current
password, enter a replacement of 15–128 characters twice, and submit. Expect
the login screen and a fresh sign-in with the replacement. **Back to sign in**
ends the fixture session. In the admin or employee fixture, **Sign out** returns
to login, and using browser Back or reopening a protected path through the SPA
keeps it closed. Reloading a URL with `?as=` seeds a new fixture for that review.

Use Tab and Escape to check dialog focus and dismissal, then switch among light,
dark, and system themes at narrow and desktop widths. Browser storage should
contain at most the theme preference. Stop both Vite servers with Ctrl+C when
finished.

### Review the Knowledge Library with test fixtures

From `apps/web`, start the isolated fixture when manual review is scheduled.

```powershell
npm run dev -- --config tests/browser/vite.config.ts
```

- Open `http://127.0.0.1:5174/knowledge?as=admin` or `?as=employee`. Check Company and Private, search by name, filter by status, and use Next and Previous. Switching accounts should clear the previous view. Only the owner sees private documents.
- Open **Operations handbook** to see a READY active version and a newer version still processing. Open **Records retention** for paginated history, PDF download, and an eligible reindex. Use **Supplier onboarding** to retry a failed version, and use a disposable fixture document to check delete confirmation.
- Upload a small synthetic PDF. The administrator may select Company or Private. The employee may select Private. Open `http://127.0.0.1:5174/knowledge?as=admin&scenario=error` to exercise **Retry documents**.
- Check Tab and Escape in dialogs, narrow viewport layout, and light, dark, and system themes. Stop the fixture with Ctrl+C. Fixture data lives in memory and resets on reload.

### Review the Knowledge Library against the local API

For final project review, use the normal authenticated frontend at
`http://127.0.0.1:5173/knowledge` with the backend running and Flyway applied
through V027. Follow the local identity setup below. As an admin, review both
visibility views, upload a synthetic PDF, inspect detail and history, download
the original, and confirm deletion. With ingestion disabled, new uploads stay
PENDING. With the dispatcher and ingestion worker enabled, verify that a valid
text PDF reaches READY. Check that a second account sees company documents and its own
private documents. Company management controls are available to admins, and
another user's private document link returns unavailable.

Run retry and reindex checks with the [disposable lifecycle fixtures](#review-document-lifecycle-mutations).
Use the operator's disposable environment to exercise replay and verify that
it creates no duplicate durable job. Switch accounts and verify that filters
and private results are cleared. Stop the review servers after verification.

### Verify Stage 04 in disposable infrastructure

From the repository root, run the upgrade regression and fresh-install security
checks. Both use separate disposable databases and remove their own volumes.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -StageVerification -UpgradeFrom014
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/integration/verify_database_transactions.ps1 -SecurityOnly
docker compose config --quiet
git diff --check
```

Run `npm test`, `npm run lint`, `npm run typecheck`, and `npm run build` from
`apps/web`. Live browser and Swagger review is deferred to final project
review. Use disposable READY and FAILED documents for lifecycle checks.

### Connect the normal frontend to the local identity API

These commands are for the operator to run manually. Stop the isolated fixture
with Ctrl+C before reviewing real integration. Run the Compose commands from
the repository root. Keep existing database and role passwords in the ignored
`.env`. Use `.env.example` as a reference for any missing settings.

```dotenv
CONTEXTOPS_ENV=local
AUTH_TENANT_SLUG=your-existing-company-slug
AUTH_CSRF_SECRET='<paste a random secret generated from at least 32 bytes>'
AUTH_ALLOWED_ORIGINS='["http://127.0.0.1:5173"]'
AUTH_ALLOW_INSECURE_COOKIE=true
```

Use the existing tenant slug if the database is initialized. For a fresh
database choose the slug here and enter exactly the same slug at bootstrap.
Generate the CSRF secret in a password manager and keep it in `.env`. The
insecure-cookie opt-in is only for loopback HTTP during local development.
Use `127.0.0.1` consistently in browser pages and configuration.

Check the actual schema version before applying anything.

```powershell
docker compose config --quiet
docker compose up -d --wait postgres valkey
```

If role provisioning has never been run on this volume, run
`docker compose run --rm db-provision` before inspecting the schema.

```powershell
docker compose run --rm flyway info
```

The integrated stack requires migrations through V027. If info shows
pending migrations, review them and apply them only with operator approval.
If all approved migrations are already applied, skip the migrate command.

```powershell
docker compose run --rm flyway migrate
docker compose run --rm flyway validate
docker compose run --rm flyway info
docker compose up -d --build --wait backend
curl.exe -i http://127.0.0.1:8000/health/ready
```

Expect successful validation at V027, no pending
migrations, and readiness HTTP 200. The backend starts after the Flyway gate
succeeds and connects as `contextops_app`. The persistent volume stays in
place.

If the company already exists and its slug is unknown, an authorized operator
can check `SELECT slug, status FROM identity.tenants;` in DBeaver. Bootstrap
is only needed for an empty database and uses the existing maintenance role.
Run one of the [administrator bootstrap commands](#bootstrap-the-first-administrator)
interactively after explicit approval. Enter the configured company slug and
the administrator password at the prompts. Existing company and administrator
records are preserved by the bootstrap function.

Start the normal Vite server in a separate terminal from `apps/web`.

```powershell
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Open `http://127.0.0.1:5173`. Vite forwards relative `/api/v1` requests to
`127.0.0.1:8000` and preserves the browser Origin header. In production,
serve the frontend and `/api/v1` on the same HTTPS origin and list that exact
origin in `AUTH_ALLOWED_ORIGINS`. Leave Secure cookies enabled. The browser
manages the HttpOnly session cookie. The app fetches a current CSRF token
before each mutation and sends that token in the request header.

After starting both servers, run these read-only rejection probes from
PowerShell to verify Origin forwarding. Both use synthetic credentials and
omit the CSRF header, so neither should attempt authentication.

```powershell
$payload = @{email='proxy-check@example.invalid'; password='synthetic origin probe password'} | ConvertTo-Json -Compress
$auth = 'http://127.0.0.1:5173/api/v1/auth'
$payload | curl.exe -si -H 'Origin: http://127.0.0.1:5173' -H 'Content-Type: application/json' --data-binary '@-' "$auth/login"
$payload | curl.exe -si -H 'Origin: http://untrusted.invalid' -H 'Content-Type: application/json' --data-binary '@-' "$auth/login"
```

Expect 403 `INVALID_CSRF` for the allowed origin and 403 `ORIGIN_DENIED`
for the foreign origin. In the browser, use this sequence to review sessions
and employee access.

1. Visit `/overview` in a fresh browser session. Expect a sign-in redirect.
   Submit invalid credentials for a generic error. Sign in as an administrator
   and refresh Overview. The existing session should be restored.
2. Open Employees and use a synthetic employee for create, detail, filters,
   pagination, role change and restore, password reset, deactivation, and
   reactivation. Keep the latest temporary password local. It is visible only
   in the immediate create or reset result dialog.
3. Sign in as that employee in a separate incognito window. Expect the
   mandatory change form, then a fresh sign-in after changing the password.
   After signing in with the replacement, direct access to `/admin/employees`
   is denied. From the employee browser console, inspect only the status and
   code for a direct backend authorization check.

   ```javascript
   await fetch("/api/v1/employees", { credentials: "same-origin", cache: "no-store" })
     .then(async (response) => ({ status: response.status, code: (await response.json()).code }))
   ```

   Expect `{status: 403, code: "ADMIN_REQUIRED"}` after changing the password.
4. To check revocation, deactivate the synthetic employee from the admin
   window and refresh a protected route in the employee window. Expect
   redirection to sign-in. Confirm logout also closes protected routes and
   survives a refresh. To review unavailable-service behavior without stopping
   persistent services, temporarily block `/api/v1/auth/me` in browser
   DevTools and reload. Expect a session error and retry action.
5. In Network, check the relative identity routes and the CSRF request before
   mutations. Browser storage should contain at most the theme preference.
   Keep passwords, cookie values and CSRF tokens out of screenshots and logs.

For database review, connect DBeaver to `127.0.0.1:5433/contextops` with the
existing operator credentials and use the
[non-secret employee and audit projections](#review-employee-management-in-swagger).
The API uses port 8000 and the web app uses 5173. Stop Vite with Ctrl+C and
stop Compose manually when finished.

```powershell
docker compose stop backend valkey postgres
```

### Verify knowledge execution and reconnects

Run `powershell -NoProfile -File tests/integration/verify_database_transactions.ps1 -ChatVerification`
for a disposable Flyway, PostgreSQL, Valkey and Celery check with synthetic evidence
and a fake model. The harness removes its own containers and database volume.

For manual review, use the existing retrieval model mounts, local Ollama, worker
and dispatcher credentials and authenticated API configuration. Delivery defaults
to disabled. Enabling it can process previously submitted knowledge jobs.

```powershell
$env:INTERACTIVE_ENABLED = "true"
docker compose -f compose.yaml -f compose.retrieval.yaml --profile interactive --profile dispatcher up -d --build backend interactive-worker outbox-dispatcher
```

1. Sign in and use the session cookie, allowed Origin and CSRF token for mutations.
   Create a KNOWLEDGE conversation and submit a message with a new client_message_id.
   Expect 202. GET the execution URL in Location and open its `/events` suffix
   with authenticated fetch. A missing worker leaves the job pending.
2. Resume with the last complete SSE id in `Last-Event-ID`. Expect only later
   events. On `stream.resync_required`, reload execution detail and history.
   Heartbeat comments arrive every 15 seconds. Closing the stream releases a
   slot and leaves execution running. Durable replay ends seven days after completion.
3. On `message.completed`, fetch the supplied history URL and match message_id.
   Only committed messages and freshly authorized citations are authoritative.
   Provisional deltas and Valkey delta replay are deferred. No raw provider JSON
   or partial citations are streamed.
4. POST `/api/v1/executions/{id}/cancel` during another run. Expect 202 when
   cancellation wins, or 200 with the existing terminal result. DELETE the
   conversation and expect 204 followed by 404 for history, detail and events.
   Deletion invalidates undispatched actions. A dispatched write may still complete.
   Physical cleanup is deferred.

```powershell
docker compose -f compose.yaml -f compose.retrieval.yaml --profile interactive --profile dispatcher stop interactive-worker outbox-dispatcher backend
Remove-Item Env:INTERACTIVE_ENABLED
```

### Verify agent execution

Run `powershell -NoProfile -File tests/integration/verify_database_transactions.ps1 -AgentVerification`
for the disposable worker checks with fake inference and Gmail reads. The tests
use the interactive queue and restricted worker, dispatcher and checkpoint logins.

For later manual testing, configure a distinct `CONTEXTOPS_CHECKPOINTER_PASSWORD`
before role provisioning and apply Flyway through V027. The interactive worker
needs that login for AGENT jobs. For Gmail reads, layer `compose.gmail.yaml` and
`compose.agent.yaml` after `compose.yaml` and `compose.retrieval.yaml` and enable
the gmail profile with the configured local keys and OAuth credentials.
The worker can use document retrieval without the optional Gmail configuration.

Submit a message in an AGENT conversation and follow the same Location and SSE
cursor flow. Expect tool activity and either a committed answer or an
`execution.awaiting_approval` event. In the latter case, reload execution detail
to check `pending_action_id`. The interactive job has finished while the action
remains pending. Approval and delivery are separate operations described below.


### Stage 12.01 action review

Run `powershell.exe -NoProfile -File tests/integration/verify_database_transactions.ps1 -ActionVerification`
from the repository root for the disposable PostgreSQL, Flyway and fake mailbox checks.

After migrating through V027, sign in with an employee session and connect Gmail.
Use the session CSRF token and allowed Origin for mutations. In Swagger, POST
`/api/v1/actions` with a fresh Idempotency-Key and this example.

```json
{"action_type":"SEND_EMAIL","payload":{"to":["review@example.invalid"],"subject":"Review","body":"Example"}}
```

Expect 201. GET the collection and detail (200). PATCH the detail with
`expected_version_id` from `current_version.id` and the complete replacement
payload (200). POST the old version_id and payload_hash to the approve endpoint
(409), then the current pair (202). Repeat for the same approval ID. Another
owner receives 404. On separate proposals, reject with the exact pair or
cancel without a body (200). Rejection ends a linked execution with ordered
action.completed and execution.completed events. Cancellation uses the existing
execution cancellation path. Neither operation sends mail.

#### Stage 12.03 action delivery

Keep `ACTIONS_ENABLED=false` until controlled verification. V026 permits delivery,
and enabling the worker can process earlier approvals that remain valid. Review
pending approvals first. The default configuration leaves action delivery off.

For disposable verification build the local development image once with
`docker compose --profile dev build backend-dev`. Run
`powershell.exe -NoProfile -File tests/integration/verify_database_transactions.ps1 -ActionWorkerVerification`.
The suite uses restricted roles, local checkpoints, a fake model and mock Gmail.

For separately authorized Stage 15 write checks, apply Flyway through V027 and use the existing Gmail, retrieval and
agent overlays with `compose.yaml`. Configure OAuth, worker and checkpoint passwords,
the MCP key pair and discovery token as in the agent setup. Enable the `gmail`,
`interactive`, `dispatcher` and `actions` profiles, `INTERACTIVE_ENABLED=true` and
`ACTIONS_ENABLED=true`. Rebuild the affected images. The interactive worker handles
AGENT_RESUME. Only the action-worker consumes the actions queue. No public MCP port
or additional model tools are required.

After an explicitly approved controlled draft, send or reply, check the action
detail, provider IDs, sanitized audit and final assistant message. Approval of an
agent proposal resumes its checkpoint and schedules one action. Gmail acceptance
does not confirm recipient delivery. Cancelled or rejected proposals must not send.

An expired dispatch or ambiguous result becomes UNCERTAIN. Read-only checks run
with successive delays of 30, 120, 600, 1200 and 2400 seconds while eligible. The owner can POST an empty body to
`/api/v1/actions/{id}/reconcile` with CSRF and Origin (202, existing work coalesces).
The worker calls the signed private `/internal/reconcile` endpoint outside tool
discovery. A unique verified Gmail match can confirm success. Missing, conflicting
or incomplete evidence leaves the action uncertain. Never resend on this basis.
