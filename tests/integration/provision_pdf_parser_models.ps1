param([Parameter(Mandatory)][string]$Destination)

$ErrorActionPreference = 'Stop'
$layoutRepo = 'docling-project/docling-layout-heron'
$layoutRevision = '8f39ad3c0b4c58e9c2d2c84a38465abf757272d8'
$tableRepo = 'docling-project/docling-models'
$tableRevision = 'fc0f2d45e2218ea24bce5045f58a389aed16dc23'
$files = @(
    @($layoutRepo, $layoutRevision, 'config.json', 'fdea30805ce2f5666b147fca941dcdd27ad468e27d6ed21902207d3da056a97d'),
    @($layoutRepo, $layoutRevision, 'preprocessor_config.json', 'cd38cd59999e7a95d68e487fbe5132df3d4e5c32a0836add57e6126ba0c4eaf1'),
    @($layoutRepo, $layoutRevision, 'model.safetensors', '00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c'),
    @($tableRepo, $tableRevision, 'model_artifacts/tableformer/accurate/tm_config.json', '984e122ceb8ccf84d84c9d2882f6f2302a44b4f1e577babd6289892c36f3cffd'),
    @($tableRepo, $tableRevision, 'model_artifacts/tableformer/accurate/tableformer_accurate.safetensors', '2a7d6c924b3cd12fb99a09280ca9c33a89c5d60b93253617d2e088c1a40374d9')
)

foreach ($file in $files) {
    $repo, $revision, $name, $expected = $file
    $target = Join-Path (Join-Path $Destination $repo.Replace('/', '--')) $name
    New-Item -ItemType Directory -Path (Split-Path $target) -Force | Out-Null
    if (Test-Path -LiteralPath $target) {
        if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $expected) {
            throw "Existing model file has an unexpected checksum: $name"
        }
        continue
    }
    $partial = "$target.$([guid]::NewGuid().ToString('N')).partial"
    try {
        Write-Output "Provisioning $repo/$name"
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -UseBasicParsing -TimeoutSec 180 `
            -Uri "https://huggingface.co/$repo/resolve/$revision/$name" -OutFile $partial
        if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $expected) {
            throw "Model checksum mismatch: $name"
        }
        Move-Item -LiteralPath $partial -Destination $target
    } finally {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial }
    }
}
