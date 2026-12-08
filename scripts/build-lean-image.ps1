[CmdletBinding()]
param(
    [string]$Tag = 'fgl-lean-sandbox:latest'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$dockerfile = Join-Path $root 'services\graph-api\Dockerfile.lean'
$context = Join-Path $root 'services\graph-api'

& docker build -f $dockerfile -t $Tag $context
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$digest = (& docker image inspect --format '{{.Id}}' $Tag).Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($digest)) {
    throw "Failed to inspect image digest for $Tag."
}

Write-Host "Built Lean 4 sandbox image: $Tag"
Write-Host "Pinned digest: $digest"
Write-Host ""
Write-Host "Usage (PowerShell):"
Write-Host "  `$env:FGL_LEAN_SANDBOX_IMAGE = '$digest'"
Write-Host "Usage (bash):"
Write-Host "  export FGL_LEAN_SANDBOX_IMAGE='$digest'"
