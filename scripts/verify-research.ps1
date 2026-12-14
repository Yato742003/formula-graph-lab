[CmdletBinding()]
param([switch]$IncludeIntegration)

$ErrorActionPreference = 'Stop'
$researchRoot = Split-Path -Parent $PSScriptRoot
$researchPython = Join-Path $researchRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $researchPython)) {
    throw 'Missing .venv Python. Install the project development dependencies first.'
}

function Invoke-ResearchCheck {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Verification failed: $Executable (exit $LASTEXITCODE)"
    }
}

Push-Location (Join-Path $researchRoot 'services\graph-api')
try {
    Invoke-ResearchCheck $researchPython @('-m', 'ruff', 'check', 'app', 'tests', '../../scripts/sync_openapi_types.py')
    Invoke-ResearchCheck $researchPython @(
        '-m', 'pytest', '-m', 'not integration and not live and not sandbox', '-q'
    )
} finally {
    Pop-Location
}

Push-Location $researchRoot
try {
    Invoke-ResearchCheck (Join-Path $researchRoot 'node_modules\.bin\oxlint.cmd') @()
    Invoke-ResearchCheck (Join-Path $researchRoot 'node_modules\.bin\tsc.cmd') @(
        '--noEmit', '--incremental', 'false'
    )
    Invoke-ResearchCheck (Join-Path $researchRoot 'node_modules\.bin\vitest.cmd') @(
        'run', '--config', 'vitest.config.ts'
    )
    if (Get-Command cargo -ErrorAction SilentlyContinue) {
        Invoke-ResearchCheck 'cargo' @(
            'test', '--manifest-path', 'crates/formula-layout-wasm/Cargo.toml', '--quiet'
        )
        Invoke-ResearchCheck 'cargo' @(
            'test', '--manifest-path', 'services/graph-api/crates/fgl-egraph-rs/Cargo.toml', '--quiet'
        )
    }
    if ($IncludeIntegration) {
        # The existing runner creates its own isolated Neo4j Compose project.
        $psExe = if (Get-Command pwsh -ErrorAction SilentlyContinue) { 'pwsh' } else { 'powershell.exe' }
        Invoke-ResearchCheck $psExe @(
            '-NoProfile', '-File', (Join-Path $PSScriptRoot 'test-integration.ps1')
        )
    }
} finally {
    Pop-Location
}
