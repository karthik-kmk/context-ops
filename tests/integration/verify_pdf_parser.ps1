param([Parameter(Mandatory)][string]$ModelDirectory)

$ErrorActionPreference = 'Stop'
$models = (Resolve-Path -LiteralPath $ModelDirectory).Path
$image = 'contextops-parser-verification:' + [guid]::NewGuid().ToString('N')

try {
    docker build --platform linux/amd64 --target parser-development --tag $image ./apps/backend
    if ($LASTEXITCODE -ne 0) { throw 'Parser verification image build failed.' }

    docker run --rm --platform linux/amd64 --network none --read-only --memory 4g --cpus 2 `
        --tmpfs /tmp:rw,nosuid,nodev,noexec,size=128m `
        --mount "type=bind,source=$models,target=/models,readonly" `
        --env CONTEXTOPS_DOC_PARSER_MODELS=/models `
        $image python -m pytest -s -o cache_dir=/tmp/parser-pytest-cache tests/unit/test_docling_parser.py
    if ($LASTEXITCODE -ne 0) { throw 'Disposable PDF parser verification failed.' }
} finally {
    if (docker image ls --quiet $image) {
        docker image rm $image
        if ($LASTEXITCODE -ne 0) { throw 'Parser verification image could not be removed.' }
    }
}
