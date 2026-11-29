$ErrorActionPreference = 'Stop'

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
    environment:
      CONTEXTOPS_ENV: test
      CONTEXTOPS_DATABASE_INTEGRATION: "1"
      POSTGRES_HOST: postgres
      POSTGRES_PORT: "5432"
      CONTEXTOPS_APP_PASSWORD: ${CONTEXTOPS_APP_PASSWORD:?Set a disposable app password}
'@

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

$passwordKeys = @('POSTGRES_PASSWORD', 'CONTEXTOPS_MIGRATOR_PASSWORD', 'CONTEXTOPS_APP_PASSWORD',
                  'CONTEXTOPS_WORKER_PASSWORD', 'CONTEXTOPS_MAINTENANCE_PASSWORD')
$originalPasswords = @{}

try {
    foreach ($key in $passwordKeys) {
        $originalPasswords[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, [guid]::NewGuid().ToString('N'), 'Process')
    }
    Invoke-TransactionCompose config --quiet
    Invoke-TransactionCompose up -d --wait postgres valkey
    Invoke-TransactionCompose run --rm db-provision
    Invoke-TransactionCompose run --rm flyway migrate
    Invoke-TransactionCompose run --rm flyway validate
    Invoke-TransactionCompose run --rm flyway info
    Invoke-TransactionCompose exec -T postgres psql -X -U contextops_admin -d contextops -f /verification/seed_security_disposable.sql
    Invoke-TransactionCompose --profile dev build backend-dev backend
    Invoke-TransactionCompose --profile dev run --rm --no-deps backend-dev pytest
    Invoke-TransactionCompose up -d --wait backend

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
        Invoke-TransactionCompose down --volumes
    } finally {
        foreach ($key in $originalPasswords.Keys) {
            [Environment]::SetEnvironmentVariable($key, $originalPasswords[$key], 'Process')
        }
    }
}
