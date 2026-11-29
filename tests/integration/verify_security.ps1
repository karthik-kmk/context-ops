$ErrorActionPreference = 'Stop'

$project = 'contextops-security-' + [guid]::NewGuid().ToString('N').Substring(0, 10)
$override = @'
services:
  postgres:
    ports: !reset []
    volumes: !override
      - ./tests/integration:/verification:ro
    tmpfs:
      - /var/lib/postgresql/data
  db-provision:
    volumes:
      - ./tests/integration:/verification:ro
'@

function Invoke-SecurityCompose {
    $override | docker compose -p $project -f compose.yaml -f - @args
    if ($LASTEXITCODE -ne 0) {
        throw "Disposable Compose command failed with exit $LASTEXITCODE."
    }
}

$passwordKeys = @('POSTGRES_PASSWORD', 'CONTEXTOPS_MIGRATOR_PASSWORD', 'CONTEXTOPS_APP_PASSWORD',
                  'CONTEXTOPS_WORKER_PASSWORD', 'CONTEXTOPS_MAINTENANCE_PASSWORD')
$originalPasswords = @{}

try {
    foreach ($key in $passwordKeys) {
        $originalPasswords[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, [guid]::NewGuid().ToString('N'), 'Process')
    }

    Invoke-SecurityCompose config --quiet
    Invoke-SecurityCompose up -d --wait postgres
    Invoke-SecurityCompose run --rm db-provision
    Invoke-SecurityCompose run --rm db-provision
    Invoke-SecurityCompose run --rm flyway migrate
    Invoke-SecurityCompose run --rm flyway validate
    Invoke-SecurityCompose run --rm flyway info
    Invoke-SecurityCompose run --rm flyway migrate

    $suites = @(
        'verify_identity_migrations.sql', 'verify_knowledge_migration.sql', 'verify_agent_migration.sql',
        'verify_integrations_migration.sql', 'verify_actions_migration.sql', 'verify_infra_audit_migrations.sql',
        'verify_checkpoints_migration.sql', 'verify_constraints_and_indexes.sql'
    )
    foreach ($suite in $suites) {
        Invoke-SecurityCompose exec -T postgres psql -X -U contextops_admin -d contextops -f "/verification/$suite"
    }
    Invoke-SecurityCompose exec -T postgres sh -c "tr -d '\r' < /verification/verify_agent_concurrency.sh | sh"
    Invoke-SecurityCompose run --rm -T --no-deps --entrypoint sh db-provision -c "tr -d '\r' < /verification/verify_security_logins.sh | sh"
} finally {
    try {
        Invoke-SecurityCompose down
    } finally {
        foreach ($key in $originalPasswords.Keys) {
            [Environment]::SetEnvironmentVariable($key, $originalPasswords[$key], 'Process')
        }
    }
}
