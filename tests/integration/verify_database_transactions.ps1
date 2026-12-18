param(
    [switch]$StageVerification,
    [switch]$SecurityOnly,
    [switch]$ReviewBootstrap,
    [switch]$ReviewAuth,
    [switch]$UpgradeFrom014,
    [switch]$WorkerVerification,
    [switch]$DeliveryVerification,
    [string]$IngestionModels,
    [string]$RetrievalModels,
    [string]$HybridModels,
    [string]$RerankerModels,
    [string]$EvidenceModels,
    [string]$SearchModels,
    [switch]$RetrievalEvaluation,
    [switch]$AnswerEvaluation,
    [switch]$RealOllama,
    [string]$RetrievalImage,
    [switch]$GraphVerification,
    [switch]$ActionWorkerVerification,
    [switch]$MaintenanceVerification,
    [switch]$UpgradeFrom026,
    [switch]$WriteGrantVerification,
    [switch]$ActionVerification,
    [switch]$AgentVerification,
    [switch]$ChatVerification,
    [switch]$GmailVerification,
    [switch]$KeywordVerification
)

$ErrorActionPreference = 'Stop'
if ($RealOllama -and -not $AnswerEvaluation) { throw 'RealOllama requires AnswerEvaluation' }
if ($AnswerEvaluation -and -not $RetrievalImage) { throw 'AnswerEvaluation requires RetrievalImage' }
if (($RetrievalEvaluation -or $RetrievalImage) -and -not $SearchModels) {
    throw 'Retrieval evaluation and deployment verification require -SearchModels'
}
if ($RetrievalImage -and $RetrievalImage -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._:/-]*$') {
    throw 'Invalid retrieval image reference'
}

$project = 'contextops-transactions-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$override = @'
services:
  postgres:
    ports: !reset []
    volumes:
      - ./tests/integration:/verification:ro
  valkey:
    volumes: !reset []
    tmpfs:
      - /data
  backend:
    ports: !reset []
  backend-dev:
    volumes:
      - ./tests/integration:/verification:ro
    environment:
      CONTEXTOPS_ENV: test
      CONTEXTOPS_DATABASE_INTEGRATION: "1"
      POSTGRES_HOST: postgres
      VALKEY_HOST: valkey
      POSTGRES_PORT: "5432"
      CONTEXTOPS_APP_PASSWORD: ${CONTEXTOPS_APP_PASSWORD:?Set a disposable app password}
      CONTEXTOPS_TEST_ADMIN_PASSWORD: ${POSTGRES_PASSWORD:?Set a disposable fixture password}
  db-provision:
    volumes:
      - ./tests/integration:/verification:ro
'@

if ($IngestionModels) { $DeliveryVerification = $true }
if ($IngestionModels -or $RetrievalModels -or $HybridModels -or $RerankerModels -or $EvidenceModels -or $SearchModels) {
    $modelRoot = if ($IngestionModels) { $IngestionModels } elseif ($RetrievalModels) { $RetrievalModels } elseif ($HybridModels) { $HybridModels } elseif ($RerankerModels) { $RerankerModels } elseif ($EvidenceModels) { $EvidenceModels } else { $SearchModels }
    $modelPath = (Resolve-Path -LiteralPath $modelRoot).Path.Replace('\', '/')
    $modelMemory = if ($SearchModels) { '4g' } else { '5g' }
    $originalService = @'
  backend-dev:
    volumes:
      - ./tests/integration:/verification:ro
    environment:
'@
    $modelService = @"
  backend-dev:
    cpus: 2
    mem_limit: $modelMemory
    build:
      target: parser-development
    volumes:
      - ./tests/integration:/verification:ro
      - type: bind
        source: '$($modelPath.Replace("'", "''"))'
        target: /models
        read_only: true
    environment:
      CONTEXTOPS_INGESTION_TEST_MODELS: /models
      HF_HUB_OFFLINE: "1"
      TRANSFORMERS_OFFLINE: "1"
"@
    $override = $override.Replace($originalService, $modelService)
    if ($RetrievalImage) {
        $deployment = @"
  backend:
    image: '$RetrievalImage'
    build: !reset null
    ports: !reset []
    cpus: 2
    mem_limit: 4g
    environment:
      CONTEXTOPS_ENV: local
      AUTH_TENANT_SLUG: security-a
      AUTH_CSRF_SECRET: $([guid]::NewGuid().ToString('N'))$([guid]::NewGuid().ToString('N'))
      AUTH_ALLOWED_ORIGINS: '["http://backend:8000"]'
      AUTH_ALLOW_INSECURE_COOKIE: "true"
      RETRIEVAL_ENABLED: "true"
      RETRIEVAL_BGE_MODELS_ROOT: /models/bge
      RETRIEVAL_RERANK_ENABLED: "true"
      RETRIEVAL_MINILM_MODELS_ROOT: /models/minilm
    volumes:
      - type: bind
        source: '$($modelPath.Replace("'", "''"))'
        target: /models
        read_only: true
"@
        if ($AnswerEvaluation) {
            $deployment = $deployment.Replace('      RETRIEVAL_ENABLED:', "      OLLAMA_BASE_URL: http://127.0.0.1:11435`n      RETRIEVAL_ENABLED:")
            if ($RealOllama) {
                $deployment = $deployment.Replace('    cpus: 2', "    networks: [default, inference]`n    cpus: 2")
            }
        }
        $override = $override -replace '(?m)^  backend:\r?\n    ports: !reset \[\]', $deployment
    }
}

if ($DeliveryVerification) { $WorkerVerification = $true }

if ($WorkerVerification) {
    $override += @'

  ingestion-worker:
    build:
      target: runtime
    volumes:
      - ./tests/integration:/verification:ro
    environment:
      LOG_LEVEL: INFO
      INGESTION_ENABLED: "false"
'@
}

if ($DeliveryVerification) {
    $override += @'

  outbox-dispatcher:
    environment:
      LOG_LEVEL: INFO
      INGESTION_ENABLED: "false"
'@
}

if ($IngestionModels -or $RetrievalModels -or $HybridModels -or $RerankerModels -or $EvidenceModels -or $SearchModels) {
    $override += @'

networks:
  default:
    internal: true
'@
}

if ($RealOllama) { $override += "`n  inference: {}" }

function Invoke-TransactionCompose {
    $override | docker compose -p $project -f compose.yaml -f - @args
    if ($LASTEXITCODE -ne 0) {
        throw "Disposable Compose command failed with exit $LASTEXITCODE."
    }
}

$healthProbe = @'
import json
import sys
from urllib.error import HTTPError
from urllib.request import urlopen

def probe(path):
    try:
        with urlopen('http://127.0.0.1:8000/health/' + path, timeout=5) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)

expected = int(sys.argv[1])
assert probe('live') == (200, {'status': 'ok'})
assert probe('ready') == (expected, {
    'status': 'ready' if expected == 200 else 'not_ready',
    'dependencies': {'postgres': 'up' if expected == 200 else 'down', 'valkey': 'up'},
})
print(f'Liveness 200, readiness {expected}, expected dependency status')
'@

if ($ReviewAuth) {
    $override = $override.Replace('  backend:' + [char]10 + '    ports: !reset []', @"
  backend:
    ports: !override ["127.0.0.1:18003:8000"]
    environment:
      CONTEXTOPS_ENV: local
      AUTH_TENANT_SLUG: auth-review
      AUTH_CSRF_SECRET: $([guid]::NewGuid().ToString('N'))$([guid]::NewGuid().ToString('N'))
      AUTH_ALLOWED_ORIGINS: '["http://127.0.0.1:18003"]'
      AUTH_ALLOW_INSECURE_COOKIE: "true"
"@)
}

$passwordKeys = @('POSTGRES_PASSWORD', 'CONTEXTOPS_MIGRATOR_PASSWORD', 'CONTEXTOPS_APP_PASSWORD',
                  'CONTEXTOPS_WORKER_PASSWORD', 'CONTEXTOPS_MAINTENANCE_PASSWORD')
if ($GraphVerification -or $AgentVerification) { $passwordKeys += 'CONTEXTOPS_CHECKPOINTER_PASSWORD' }
if ($ActionVerification -or $DeliveryVerification -or $ChatVerification -or $AgentVerification) { $passwordKeys += 'CONTEXTOPS_DISPATCHER_PASSWORD' }
if ($MaintenanceVerification) { $ActionWorkerVerification = $true }
if ($WriteGrantVerification -or $ActionWorkerVerification) {
    if ($ActionWorkerVerification) { $passwordKeys += @('CONTEXTOPS_CHECKPOINTER_PASSWORD','CONTEXTOPS_DISPATCHER_PASSWORD') }
    $passwordKeys += 'CONTEXTOPS_MCP_PASSWORD'
    # Use the local development image with current sources mounted read-only.
    $override = $override.Replace('  backend-dev:', @"
  backend-dev:
    image: contextops-backend-dev:latest
"@).Replace('      CONTEXTOPS_ENV: test', @"
      PYTHONPATH: /app/src:/app/mcp
      CONTEXTOPS_ENV: test
"@)
}
$originalPasswords = @{}

try {
    foreach ($key in $passwordKeys) {
        $originalPasswords[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, [guid]::NewGuid().ToString('N'), 'Process')
    }
    Invoke-TransactionCompose config --quiet
    Invoke-TransactionCompose up -d --wait postgres
    if (-not $SecurityOnly -and -not $ReviewBootstrap) { Invoke-TransactionCompose up -d --wait valkey }
    Invoke-TransactionCompose run --rm db-provision
    if ($UpgradeFrom026) {
        Invoke-TransactionCompose run --rm flyway -target=026 migrate
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -f /verification/seed_security_disposable.sql
    }
    if ($UpgradeFrom014) {
        Invoke-TransactionCompose run --rm flyway -target=014 migrate
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -c "INSERT INTO identity.tenants (name, slug) VALUES ('Upgrade sentinel', 'upgrade-sentinel');"
    }
    Invoke-TransactionCompose run --rm flyway migrate
    if ($UpgradeFrom014) {
        $preserved = Invoke-TransactionCompose exec -T postgres psql -X -At -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -c "SELECT name FROM identity.tenants WHERE slug = 'upgrade-sentinel';"
        if ($preserved -ne 'Upgrade sentinel') { throw 'V014 upgrade sentinel was not preserved.' }
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -c "DELETE FROM identity.tenants WHERE slug = 'upgrade-sentinel';"
        'Upgrade from V014 preserved pre-existing identity data'
    }
    Invoke-TransactionCompose run --rm flyway validate
    if ($UpgradeFrom026) {
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -c "SELECT 1 / count(*) FROM knowledge.document_versions; SET ROLE contextops_maintenance; SELECT infra.prepare_cleanup(),infra.retain_batch();"
        return
    }
    Invoke-TransactionCompose run --rm flyway info
    if ($WriteGrantVerification -or $ActionWorkerVerification) {
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -f /verification/seed_security_disposable.sql
        if ($ActionWorkerVerification) {
            if ($MaintenanceVerification) {
                Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_MAINTENANCE_PASSWORD -e CONTEXTOPS_CHECKPOINTER_PASSWORD -e CONTEXTOPS_DISPATCHER_PASSWORD -e CONTEXTOPS_WORKER_PASSWORD -e CONTEXTOPS_MCP_PASSWORD -v ./apps/backend/src:/app/src:ro -v ./apps/backend/tests:/app/tests:ro -v ./apps/gmail-mcp:/app/mcp:ro backend-dev pytest -q -p no:cacheprovider --tb=short tests/integration/test_action_worker.py tests/integration/test_maintenance.py
                return
            }
            Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_CHECKPOINTER_PASSWORD -e CONTEXTOPS_DISPATCHER_PASSWORD -e CONTEXTOPS_WORKER_PASSWORD -e CONTEXTOPS_MCP_PASSWORD -v ./apps/backend/src:/app/src:ro -v ./apps/backend/tests:/app/tests:ro -v ./apps/gmail-mcp:/app/mcp:ro backend-dev pytest -q -p no:cacheprovider --tb=short tests/integration/test_action_worker.py
            return
        }
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_WORKER_PASSWORD -e CONTEXTOPS_MCP_PASSWORD -v ./apps/backend/src:/app/src:ro -v ./apps/backend/tests:/app/tests:ro -v ./apps/gmail-mcp:/app/mcp:ro backend-dev pytest -q -p no:cacheprovider --tb=short tests/integration/test_write_grants.py
        return
    }
    if ($ActionVerification) {
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -f /verification/seed_security_disposable.sql
        Invoke-TransactionCompose --profile dev build backend-dev
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_DISPATCHER_PASSWORD -e CONTEXTOPS_WORKER_PASSWORD backend-dev pytest -q --tb=short tests/integration/test_action_api.py
        return
    }
    if ($AgentVerification) {
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -f /verification/seed_security_disposable.sql
        Invoke-TransactionCompose --profile dev build backend-dev
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_CHECKPOINTER_PASSWORD -e CONTEXTOPS_WORKER_PASSWORD -e CONTEXTOPS_DISPATCHER_PASSWORD -e CONTEXTOPS_DELIVERY_INTEGRATION=1 backend-dev pytest -q --tb=short tests/integration/test_execution.py::test_delivery tests/integration/test_agent_worker.py tests/integration/test_chat_api.py::test_routes
        return
    }
    if ($GraphVerification) {
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -f /verification/seed_security_disposable.sql
        Invoke-TransactionCompose --profile dev build backend-dev
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_CHECKPOINTER_PASSWORD -e CONTEXTOPS_WORKER_PASSWORD backend-dev pytest -q tests/integration/test_graph_pg.py
        return
    }
    if ($GmailVerification) {
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -f /verification/seed_security_disposable.sql
        Invoke-TransactionCompose --profile dev build backend-dev
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev pytest -q tests/integration/test_gmail_oauth.py tests/integration/test_gmail_lifecycle.py tests/integration/test_mail_api.py tests/unit/test_google.py tests/unit/test_gmail.py
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev mypy src/contextops/modules/integrations src/contextops/modules/actions/invalidation.py src/contextops/bootstrap/api.py src/contextops/shared/config.py
        return
    }
    if ($ChatVerification) {
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -f /verification/seed_security_disposable.sql
        Invoke-TransactionCompose --profile dev build backend-dev
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_WORKER_PASSWORD -e CONTEXTOPS_DISPATCHER_PASSWORD -e CONTEXTOPS_DELIVERY_INTEGRATION=1 backend-dev pytest -q tests/integration/test_execution.py tests/unit/test_worker.py tests/integration/test_ingestion_delivery.py tests/unit/test_chat.py tests/integration/test_chat_pg.py tests/integration/test_chat_api.py tests/unit/test_conversation.py tests/unit/test_answer.py tests/unit/test_prompt.py tests/unit/test_ask_api.py tests/unit/test_knowledge_search.py
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev mypy src/contextops/modules/agent src/contextops/modules/identity/auth_api.py src/contextops/bootstrap/api.py src/contextops/bootstrap/retrieval.py src/contextops/bootstrap/worker.py src/contextops/bootstrap/interactive.py src/contextops/bootstrap/dispatcher.py src/contextops/shared/config.py src/contextops/shared/jobs/outbox_postgres.py src/contextops/modules/retrieval/answer.py src/contextops/modules/retrieval/prompt.py src/contextops/modules/retrieval/search.py
        return
    }
    if ($ReviewBootstrap -or $ReviewAuth) {
        Invoke-TransactionCompose --profile dev build backend-dev
        if ($ReviewAuth) {
            Invoke-TransactionCompose up -d --build --wait backend
            'Disposable auth API at http://127.0.0.1:18003. Keep this shell open until the HTTP checks finish.'
        }
        docker run --rm -it --network "${project}_default" -e POSTGRES_HOST=postgres -e POSTGRES_PORT=5432 -e CONTEXTOPS_MAINTENANCE_PASSWORD "${project}-backend-dev" sh
        if ($LASTEXITCODE -ne 0) { throw 'Disposable interactive bootstrap shell failed.' }
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -c "SELECT t.id AS tenant_id, t.name, t.slug, t.status, u.id AS user_id, u.email, u.role, u.status AS user_status, u.must_change_password FROM identity.tenants t JOIN identity.users u ON u.tenant_id = t.id;"
        return
    }
    if (-not $SecurityOnly) {
        if ($WorkerVerification -or $RetrievalModels -or $KeywordVerification -or $HybridModels -or $RerankerModels -or $EvidenceModels -or $SearchModels) {
            Invoke-TransactionCompose --profile dev build backend-dev
        } else {
            Invoke-TransactionCompose --profile dev build backend-dev backend
        }
        Invoke-TransactionCompose --profile dev run --rm -T --no-deps -e CONTEXTOPS_MAINTENANCE_PASSWORD backend-dev pytest -o cache_dir=/tmp/bootstrap-pytest-cache /verification/test_bootstrap_admin.py
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -c "DELETE FROM identity.users WHERE tenant_id IN (SELECT id FROM identity.tenants WHERE slug IN ('bootstrap-probe-a', 'bootstrap-probe-b')) AND email IN ('admin-a@example.invalid', 'admin-b@example.invalid'); DELETE FROM identity.tenants WHERE slug IN ('bootstrap-probe-a', 'bootstrap-probe-b');"
    }
    if ($StageVerification -or $SecurityOnly) {
        Invoke-TransactionCompose run --rm db-provision
        Invoke-TransactionCompose run --rm flyway migrate
        $suites = @(
            'verify_identity_migrations.sql', 'verify_knowledge_migration.sql', 'verify_agent_migration.sql',
            'verify_integrations_migration.sql', 'verify_actions_migration.sql', 'verify_infra_audit_migrations.sql',
            'verify_checkpoints_migration.sql', 'verify_constraints_and_indexes.sql'
        )
        foreach ($suite in $suites) {
            Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -f "/verification/$suite"
        }
        Invoke-TransactionCompose exec -T postgres sh -c "tr -d '\r' < /verification/verify_agent_concurrency.sh | sh"
        Invoke-TransactionCompose run --rm -T --no-deps --entrypoint sh db-provision -c "tr -d '\r' < /verification/verify_security_logins.sh | sh"
    } else {
        Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -f /verification/seed_security_disposable.sql
    }
    if ($SecurityOnly) { return }

    if ($StageVerification) {
        # Only these disposable compatibility probes get the synthetic bootstrap login.
        $originalPgPassword = [Environment]::GetEnvironmentVariable('PGPASSWORD', 'Process')
        try {
            $env:PGPASSWORD = $env:POSTGRES_PASSWORD
            $probeEnvironment = @('-e', 'PGPASSWORD', '-e', 'PGHOST=postgres',
                                  '-e', 'PGDATABASE=contextops', '-e', 'PGUSER=contextops_admin')
            Invoke-TransactionCompose --profile dev run --rm --no-deps @probeEnvironment backend-dev python /verification/verify_agent_commit_conflict.py
            Invoke-TransactionCompose --profile dev run --rm --no-deps @probeEnvironment -e LANGGRAPH_STRICT_MSGPACK=true --entrypoint sh backend-dev -c 'uv pip install --target /tmp/checkpointer langgraph-checkpoint-postgres==3.2.1 "psycopg[binary]==3.3.9" && PYTHONPATH=/tmp/checkpointer python /verification/verify_checkpoint_package.py'
        } finally {
            [Environment]::SetEnvironmentVariable('PGPASSWORD', $originalPgPassword, 'Process')
        }
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev ruff check . /verification/verify_agent_commit_conflict.py /verification/test_bootstrap_admin.py
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev ruff format --check . /verification/verify_agent_commit_conflict.py /verification/test_bootstrap_admin.py
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev mypy src
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev uv lock --check
    }
    if ($DeliveryVerification) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_WORKER_PASSWORD -e CONTEXTOPS_DISPATCHER_PASSWORD -e CONTEXTOPS_DELIVERY_INTEGRATION=1 backend-dev pytest --durations=8 tests/integration/test_ingestion_delivery.py tests/integration/test_ingestion_activation.py
    }
    if ($IngestionModels) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_DOC_PARSER_MODELS=/models/docling backend-dev pytest -s tests/unit/test_docling_parser.py
    }
    if ($RetrievalModels) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_RETRIEVAL_MODEL_DIR=/models/bge backend-dev pytest -s tests/integration/test_vector_retrieval_pg.py
    }
    if ($KeywordVerification) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev pytest -s tests/integration/test_keyword_retrieval_pg.py tests/unit/test_keyword_retrieval.py
    }
    if ($HybridModels) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_HYBRID_MODEL_DIR=/models/bge backend-dev pytest -s tests/integration/test_hybrid_retrieval_pg.py tests/unit/test_hybrid_retrieval.py
    }
    if ($RerankerModels) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_MINILM_DIR=/models backend-dev pytest -s tests/integration/test_reranked_retrieval_pg.py tests/unit/test_hybrid_retrieval.py
    }
    if ($EvidenceModels) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_EVIDENCE_TOKENIZER=/models/bge/tokenizer.json backend-dev pytest -s tests/integration/test_evidence_assembly_pg.py tests/unit/test_evidence_assembly.py
    }
    if ($SearchModels) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_SEARCH_MODELS=/models backend-dev pytest -s tests/integration/test_search_api.py tests/integration/test_knowledge_ask_pg.py tests/unit/test_knowledge_search.py tests/unit/test_evidence_assembly.py
    }
    if ($RetrievalImage) {
        foreach ($expected in 'reranked', 'fallback') {
            if ($expected -eq 'fallback') {
                $override = $override.Replace('RETRIEVAL_MINILM_MODELS_ROOT: /models/minilm', 'RETRIEVAL_MINILM_MODELS_ROOT: /models/missing')
            }
            Invoke-TransactionCompose up -d --no-build --no-deps --wait --wait-timeout 90 backend
            Invoke-TransactionCompose --profile dev run --rm --no-deps -e "CONTEXTOPS_DEPLOYMENT_EXPECTED=$expected" backend-dev pytest -s tests/integration/test_retrieval_deployment.py
            if ($AnswerEvaluation -and $expected -eq 'reranked') {
                # The probe binds only to loopback and exits with the test container.
                $savedOverride = $override
                try {
                    $override = $override.Replace('  backend-dev:', "  backend-dev:`n    network_mode: service:backend")
                    $mode = if ($RealOllama) { 'real' } else { 'fixture' }
                    Invoke-TransactionCompose --profile dev run --rm --no-deps -e "CONTEXTOPS_ANSWER_EVALUATION=$mode" backend-dev pytest -s tests/integration/test_answer_deployment.py
                } finally { $override = $savedOverride }
            }
            $backendId = Invoke-TransactionCompose ps -q backend
            Invoke-TransactionCompose stop -t 15 backend
            $exit = docker inspect --format '{{.State.ExitCode}}' $backendId
            if ($LASTEXITCODE -ne 0 -or $exit -notin @('0', '143')) {
                throw 'Retrieval deployment did not shut down cleanly'
            }
            $shutdownLog = (Invoke-TransactionCompose logs --no-color backend) -join "`n"
            if ($shutdownLog -notmatch 'Application shutdown complete') {
                throw 'Retrieval deployment did not complete application shutdown'
            }
        }
        $artifactProbe = @'
import asyncio
from contextops.main import app
from contextops.shared.embedding import EmbeddingError, EmbeddingErrorCode

async def verify():
    try:
        async with app.router.lifespan_context(app):
            raise AssertionError('Deployment started with corrupt artifacts')
    except EmbeddingError as error:
        assert error.code is EmbeddingErrorCode.MODEL_INTEGRITY_FAILED
    print('Deployment rejected corrupt artifacts')

asyncio.run(verify())
'@
        Invoke-TransactionCompose run --rm --no-deps -e RETRIEVAL_BGE_MODELS_ROOT=/models/corrupt backend python -c $artifactProbe
    }
    if ($RetrievalEvaluation -or $RetrievalImage) {
        $modelTests = @(
            'tests/integration/test_vector_retrieval_pg.py'
            'tests/integration/test_hybrid_retrieval_pg.py'
            'tests/integration/test_reranked_retrieval_pg.py'
            'tests/integration/test_evidence_assembly_pg.py'
            'tests/unit/test_bge_embedding.py'
            'tests/unit/test_chunking.py'
            'tests/unit/test_minilm_reranker.py'
        )
        Invoke-TransactionCompose --profile dev run --rm --no-deps `
            -e CONTEXTOPS_RETRIEVAL_MODEL_DIR=/models/bge -e CONTEXTOPS_HYBRID_MODEL_DIR=/models/bge `
            -e CONTEXTOPS_EVIDENCE_TOKENIZER=/models/bge/tokenizer.json -e CONTEXTOPS_BGE_TOKENIZER=/models/bge/tokenizer.json `
            -e CONTEXTOPS_BGE_MODEL_DIR=/models/bge -e CONTEXTOPS_MINILM_DIR=/models/minilm `
            -e CONTEXTOPS_MINILM_BAD_DIR=/models/corrupt backend-dev pytest -s @modelTests
    }
    if ($RetrievalEvaluation) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_EVALUATION_MODELS=/models backend-dev pytest -s --log-level=WARNING tests/integration/test_retrieval_evaluation.py
        Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_BENCHMARK_MODELS=/models backend-dev pytest -s --log-level=WARNING tests/integration/test_retrieval_benchmark.py
    }
    Invoke-TransactionCompose --profile dev run --rm --no-deps -e CONTEXTOPS_WORKER_PASSWORD backend-dev pytest
    if (($RetrievalModels -or $KeywordVerification -or $HybridModels -or $RerankerModels -or $EvidenceModels -or $SearchModels) -and -not $WorkerVerification) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev ruff check .
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev ruff format --check .
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev mypy src
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev uv lock --check --offline
        return
    }
    if ($WorkerVerification) {
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev ruff check . /verification/verify_worker.py
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev ruff format --check . /verification/verify_worker.py
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev mypy src
        Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev uv lock --check
        Invoke-TransactionCompose build ingestion-worker
        $workerLog = (Invoke-TransactionCompose run --rm --no-deps -e INGESTION_ENABLED=false ingestion-worker) -join "`n"
        if ($workerLog -notmatch 'ingestion_worker_gated') { throw "Ingestion worker did not stay gated.`n$workerLog" }
        Invoke-TransactionCompose run --rm --no-deps ingestion-worker python /verification/verify_worker.py
        if ($DeliveryVerification) {
            $snapshotSql = @'
SELECT md5(string_agg(j.id || ':' || j.status || ':' || j.attempt_count ||
                      ':' || e.id || ':' || e.status || ':' || e.attempt_count, ',' ORDER BY j.id, e.id))
FROM infra.jobs AS j JOIN infra.outbox_events AS e ON e.job_id = j.id
WHERE j.queue_name = 'ingestion';
'@
            $beforeDispatch = Invoke-TransactionCompose exec -T postgres psql -X -At -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -c $snapshotSql
            if (-not $beforeDispatch) { throw 'Expected synthetic pending ingestion rows for the gate check.' }
            Invoke-TransactionCompose up -d --build --wait --wait-timeout 60 outbox-dispatcher
            Invoke-TransactionCompose exec -T outbox-dispatcher python -c "import os; assert os.getuid() != 0; assert os.environ['POSTGRES_USER'] == 'contextops_dispatcher'; assert {'CONTEXTOPS_MIGRATOR_PASSWORD', 'CONTEXTOPS_WORKER_PASSWORD', 'CONTEXTOPS_APP_PASSWORD', 'POSTGRES_PASSWORD', 'PGPASSWORD'}.isdisjoint(os.environ)"
            $deadline = [DateTime]::UtcNow.AddSeconds(30)
            do {
                $dispatcherLog = (Invoke-TransactionCompose logs --no-color outbox-dispatcher) -join "`n"
                if ($dispatcherLog -match 'ingestion_dispatch_gated') { break }
                Start-Sleep -Milliseconds 250
            } while ([DateTime]::UtcNow -lt $deadline)
            if ($dispatcherLog -notmatch 'ingestion_dispatch_gated') { throw "Dispatcher did not start.`n$dispatcherLog" }
            Invoke-TransactionCompose stop outbox-dispatcher
            $dispatcherLog = (Invoke-TransactionCompose logs --no-color outbox-dispatcher) -join "`n"
            if ($dispatcherLog -notmatch 'dispatcher_stopped') { throw 'Dispatcher shutdown was not clean.' }
            $afterDispatch = Invoke-TransactionCompose exec -T postgres psql -X -At -U contextops_admin -d contextops -v ON_ERROR_STOP=1 -c $snapshotSql
            if ($beforeDispatch -ne $afterDispatch) { throw 'The gated dispatcher changed ingestion delivery state.' }
            'Dispatcher started and stopped cleanly with ingestion delivery state unchanged'
        }
        return
    }
    if ($StageVerification) {
        $normalOverride = $override
        try {
            # Force validation to reject the already-applied migrations as unresolved.
            $override += @'

  flyway:
    command: ["-locations=filesystem:/missing-stage-verification-migrations", "-ignoreMigrationPatterns=", "migrate"]
'@
            $override | docker compose -p $project -f compose.yaml -f - up -d --wait --wait-timeout 60 backend
            if ($LASTEXITCODE -eq 0) { throw 'Backend startup unexpectedly passed the failing Flyway gate.' }
            $failedFlyway = Invoke-TransactionCompose ps -a -q flyway
            $flywayState = docker inspect --format '{{ .State.Status }} {{ .State.ExitCode }}' $failedFlyway
            if ($LASTEXITCODE -ne 0 -or "$flywayState" -notmatch '^exited [1-9][0-9]*$') {
                throw 'Expected Flyway to exit unsuccessfully.'
            }
            $failureLog = Invoke-TransactionCompose logs --no-color flyway
            if (($failureLog -join "`n") -notmatch 'Detected applied migration not resolved locally') {
                throw 'Expected failure from Flyway validation of unresolved migrations.'
            }
            if (Invoke-TransactionCompose ps --status running -q backend) {
                throw 'Backend ran despite Flyway failure.'
            }
            'Flyway validation failure prevented backend startup'
        } finally {
            $override = $normalOverride
        }
    }
    Invoke-TransactionCompose up -d --wait backend
    $completedFlyway = Invoke-TransactionCompose ps -a -q flyway
    $flywayState = docker inspect --format '{{ .State.Status }} {{ .State.ExitCode }}' $completedFlyway
    if ($LASTEXITCODE -ne 0 -or "$flywayState" -ne 'exited 0') {
        throw 'Expected the Flyway startup gate to complete successfully.'
    }
    'Flyway startup gate completed successfully'

    $backendId = Invoke-TransactionCompose ps -q backend
    $backendStarted = docker inspect --format '{{ .State.StartedAt }}' $backendId
    if ($LASTEXITCODE -ne 0) { throw 'Cannot inspect disposable backend start time.' }
    Invoke-TransactionCompose exec -T backend python -c "import os; assert os.environ['POSTGRES_USER'] == 'contextops_app'; assert os.environ['CONTEXTOPS_APP_PASSWORD']; assert {'POSTGRES_PASSWORD', 'PGPASSWORD', 'CONTEXTOPS_MIGRATOR_PASSWORD', 'CONTEXTOPS_WORKER_PASSWORD', 'CONTEXTOPS_MAINTENANCE_PASSWORD'}.isdisjoint(os.environ.keys()); print('Runtime environment contains only the app database credential')"
    Invoke-TransactionCompose exec -T backend python -c $healthProbe 200
    $login = Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -qAt -v ON_ERROR_STOP=1 -c "SELECT DISTINCT usename FROM pg_stat_activity WHERE application_name = 'contextops-api'"
    if ("$login" -ne 'contextops_app') { throw 'Unexpected backend database login.' }
    "Observed backend database login: $login"

    Invoke-TransactionCompose stop postgres
    Invoke-TransactionCompose exec -T backend python -c $healthProbe 503
    Invoke-TransactionCompose up -d --wait postgres
    Invoke-TransactionCompose exec -T backend python -c $healthProbe 200
    $startedAfterRecovery = docker inspect --format '{{ .State.StartedAt }}' $backendId
    if ($LASTEXITCODE -ne 0 -or $startedAfterRecovery -ne $backendStarted) {
        throw 'Backend process restarted during database outage.'
    }
    'Readiness recovered without restarting the backend'
} finally {
    try {
        # This randomly named project owns its own database volume.
        if ($WorkerVerification) {
            Invoke-TransactionCompose --profile dev --profile worker --profile dispatcher down --volumes --rmi local
        } else {
            Invoke-TransactionCompose down --volumes
        }
    } finally {
        foreach ($key in $originalPasswords.Keys) {
            [Environment]::SetEnvironmentVariable($key, $originalPasswords[$key], 'Process')
        }
    }
}
