<#
.SYNOPSIS
    FormulaGraph Lab - Service Runner and Orchestrator
.DESCRIPTION
    Khoi chay toan bo he sinh thai FormulaGraph Lab bao gom:
      - Database: Neo4j (Docker Compose)
      - Backend:  Python FastAPI / Graph API (Uvicorn voi Hot-reload)
      - Frontend: Vinext / React 19 RSC (Vite voi HMR)
.PARAMETER Stop
    Dung toan bo cac tien trinh Frontend, Backend va Neo4j container.
.PARAMETER NoDocker
    Bo qua khoi dong Docker/Neo4j (chay FE va BE o che do Offline/Demo ma khong bi crash).
.PARAMETER Restart
    Khoi dong lai toan bo cac dich vu tu dau.
.EXAMPLE
    .\scripts\run.ps1
.EXAMPLE
    .\scripts\run.ps1 -Stop
.EXAMPLE
    .\scripts\run.ps1 -NoDocker
#>

[CmdletBinding()]
param(
    [switch]$Stop,
    [switch]$NoDocker,
    [switch]$NoNgrok,
    [switch]$Restart,
    [switch]$WithSandbox,
    [ValidateRange(1,65535)][int]$ApiPort = 8000
)

$ErrorActionPreference = "Continue"
$ProjectRoot = if ($PSScriptRoot) { Split-Path -Parent $PSScriptRoot } else { (Get-Location).Path }
$PidFile = Join-Path $ProjectRoot ".services.pids.json"
$EnvFile = Join-Path $ProjectRoot ".env"
$VinextLock = Join-Path $ProjectRoot ".vinext\dev\lock.json"
$LogDir = Join-Path $ProjectRoot ".logs"
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$NgrokDomain = "anissa-unmeant-leticia.ngrok-free.dev"
$PublicGraphUrl = "https://$NgrokDomain"

function New-SecureHex {
    param([int]$ByteCount = 32)
    $bytes = [byte[]]::new($ByteCount)
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return -join ($bytes | ForEach-Object { '{0:x2}' -f $_ })
}

# --- CONSOLE OUTPUT HELPERS ---
function Write-Header {
    param([string]$Text)
    Write-Host "`n========================================================" -ForegroundColor DarkCyan
    Write-Host "  $Text" -ForegroundColor Cyan
    Write-Host "========================================================" -ForegroundColor DarkCyan
}

function Write-Step {
    param([string]$Step, [string]$Message)
    Write-Host "[$Step] " -ForegroundColor Yellow -NoNewline
    Write-Host $Message -ForegroundColor White
}

function Write-Success {
    param([string]$Message)
    Write-Host "  [OK] $Message" -ForegroundColor Green
}

function Write-WarningMsg {
    param([string]$Message)
    Write-Host "  [!] $Message" -ForegroundColor DarkYellow
}

function Write-ErrorMsg {
    param([string]$Message)
    Write-Host "  [X] $Message" -ForegroundColor Red
}

# --- PROCESS MANAGEMENT HELPERS ---
function Kill-ProcessTree {
    param([int]$TargetPid)
    if ($TargetPid -gt 4) {
        try {
            taskkill /PID $TargetPid /T /F 2>&1 | Out-Null
        } catch {
            Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue
        }
    }
}

function Free-PortProcesses {
    param([int]$Port)
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    $pidsToKill = $conns | ForEach-Object { $_.OwningProcess } | Where-Object { $_ -gt 4 -and $_ -ne $PID } | Select-Object -Unique
    foreach ($processId in $pidsToKill) {
        $proc = Get-Process -Id $processId -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -notin @("node", "python", "python3", "uvicorn", "workerd")) {
            Write-WarningMsg "Bo qua tien trinh '$($proc.ProcessName)' (PID: $processId) dang giu port $Port (khong phai service FormulaGraph Lab)."
            continue
        }
        Write-Step "KILL" "Giai phong port $Port (PID: $processId)..."
        Kill-ProcessTree -TargetPid $processId
    }
}

# --- RELIABLE PORT & HEALTH CHECK HELPERS (IPv4 + IPv6 Dual-stack) ---
function Test-TcpEndpoint {
    param([System.Net.IPAddress]$Address, [int]$Port, [int]$TimeoutMs = 250)
    $client = $null
    $asyncResult = $null
    try {
        $client = [System.Net.Sockets.TcpClient]::new($Address.AddressFamily)
        $asyncResult = $client.BeginConnect($Address, $Port, $null, $null)
        if ($asyncResult.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) {
            $client.EndConnect($asyncResult)
            return $true
        }
    } catch { } finally {
        if ($asyncResult) {
            try { $asyncResult.AsyncWaitHandle.Close() } catch { }
        }
        if ($client) {
            try { $client.Close() } catch { }
            $client.Dispose()
        }
    }
    return $false
}

function Test-PortListening {
    param([int]$Port, [int]$TimeoutMs = 250)
    # 1. Kiem tra qua NetTCPConnection (nhanh va ho tro ca IPv4/IPv6 listen sockets)
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($conns) {
        return $true
    }

    # 2. Thu ket noi truc tiep qua ca IPv4 loopback va IPv6 loopback
    foreach ($addr in @([System.Net.IPAddress]::Loopback, [System.Net.IPAddress]::IPv6Loopback)) {
        if (Test-TcpEndpoint -Address $addr -Port $Port -TimeoutMs $TimeoutMs) {
            return $true
        }
    }
    return $false
}

function Wait-ForPort {
    param(
        [int]$Port,
        [int]$TimeoutSeconds = 35,
        [string]$ServiceName = "Service",
        [System.Diagnostics.Process]$Process = $null,
        [string]$OutLogPath = ""
    )
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host -NoNewline "  Dang cho $ServiceName san sang tren port $Port"
    $lastMsg = ""
    while ($sw.Elapsed.TotalSeconds -lt $TimeoutSeconds) {
        # Fail-fast neu tien trinh muc tieu da bi dung
        if ($Process -and $Process.HasExited) {
            Write-Host " [Tien trinh da dung (ExitCode: $($Process.ExitCode))]" -ForegroundColor Red
            return $false
        }
        if (Test-PortListening -Port $Port) {
            Write-Host " [San sang!]" -ForegroundColor Green
            return $true
        }
        # Success-fast & hien thi tien do tu log neu co
        if ($OutLogPath -and (Test-Path $OutLogPath)) {
            $logContent = Get-Content $OutLogPath -Raw -ErrorAction SilentlyContinue
            if ($logContent -and $logContent -match "Local:\s+http://localhost:$Port") {
                Write-Host " [San sang!]" -ForegroundColor Green
                return $true
            }
            $latestLine = Get-Content $OutLogPath -Tail 1 -ErrorAction SilentlyContinue
            if ($latestLine -and $latestLine -ne $lastMsg -and ($latestLine -match "optimizer|bundling|scanning|Vite")) {
                $lastMsg = $latestLine
                Write-Host "`n    -> $latestLine" -ForegroundColor DarkYellow -NoNewline
            }
        }
        Write-Host -NoNewline "."
        Start-Sleep -Milliseconds 600
    }
    Write-Host " [Het thoi gian cho]" -ForegroundColor Red
    return $false
}

function Test-HttpEndpoint {
    param([string]$Url, [int]$TimeoutSec = 3)
    $uri = [System.Uri]$Url
    $port = if ($uri.Port -gt 0) { $uri.Port } elseif ($uri.Scheme -eq 'https') { 443 } else { 80 }
    # Probe open loopback families explicitly to avoid .NET IPv6->IPv4 2s SYN timeouts on Windows.
    $targets = @()
    if ($uri.Scheme -eq 'http' -and $uri.Host -in @('localhost', '127.0.0.1', '::1', '[::1]')) {
        if ($uri.Host -in @('localhost', '::1', '[::1]') -and (Test-TcpEndpoint -Address ([System.Net.IPAddress]::IPv6Loopback) -Port $port -TimeoutMs 150)) {
            $targets += "http://[::1]:$port$($uri.PathAndQuery)"
        }
        if ($uri.Host -in @('localhost', '127.0.0.1') -and (Test-TcpEndpoint -Address ([System.Net.IPAddress]::Loopback) -Port $port -TimeoutMs 150)) {
            $targets += "http://127.0.0.1:$port$($uri.PathAndQuery)"
        }
    } else {
        $targets = @($Url)
    }
    foreach ($target in $targets) {
        try {
            $params = @{
                Uri                = $target
                UseBasicParsing    = $true
                TimeoutSec         = $TimeoutSec
                MaximumRedirection = 0
                ErrorAction        = 'Stop'
            }
            if ($uri.Host -eq 'localhost') {
                $params.Headers = @{ Host = $uri.Authority }
            }
            $resp = Invoke-WebRequest @params
            if ($resp -and $resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400) {
                return $true
            }
        } catch { }
    }
    return $false
}

function Wait-ForHttp {
    param(
        [string[]]$Urls,
        [int]$TimeoutSeconds = 25,
        [string]$ServiceName = "Service",
        [System.Diagnostics.Process]$Process = $null
    )
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host -NoNewline "  Kiem tra HTTP health check $ServiceName"
    while ($sw.Elapsed.TotalSeconds -lt $TimeoutSeconds) {
        # Fail-fast neu tien trinh muc tieu da bi dung
        if ($Process -and $Process.HasExited) {
            Write-Host " [Tien trinh da dung (ExitCode: $($Process.ExitCode))]" -ForegroundColor Red
            return $false
        }
        foreach ($url in $Urls) {
            if (Test-HttpEndpoint -Url $url -TimeoutSec 3) {
                Write-Host " [San sang!]" -ForegroundColor Green
                return $true
            }
        }
        Write-Host -NoNewline "."
        Start-Sleep -Milliseconds 800
    }
    Write-Host " [Chua phan hoi]" -ForegroundColor Yellow
    return $false
}

function Show-RecentLog {
    param([string]$FilePath, [int]$LineCount = 12)
    if (Test-Path $FilePath) {
        Write-Host "`n  --- Chi tiet log gan nhat ($FilePath) ---" -ForegroundColor DarkGray
        Get-Content $FilePath -Tail $LineCount -ErrorAction SilentlyContinue | ForEach-Object {
            Write-Host "    $_" -ForegroundColor Gray
        }
        Write-Host "  --------------------------------------------------`n" -ForegroundColor DarkGray
    }
}

# --- STOP ALL SERVICES ---
function Stop-AllServices {
    Write-Header "DANG DUNG CAC DICH VU FORMULAGRAPH LAB"

    # 1. Dung tien trinh FE & BE & Ngrok tu file PID
    if (Test-Path $PidFile) {
        try {
            $pids = Get-Content $PidFile -Raw | ConvertFrom-Json
            if ($pids.BackendPid) {
                Write-Step "BE" "Dung tien trinh Backend (PID: $($pids.BackendPid))..."
                Kill-ProcessTree -TargetPid $pids.BackendPid
            }
            if ($pids.FrontendPid) {
                Write-Step "FE" "Dung tien trinh Frontend (PID: $($pids.FrontendPid))..."
                Kill-ProcessTree -TargetPid $pids.FrontendPid
            }
            if ($pids.NgrokPid) {
                Write-Step "NGROK" "Dung tien trinh Ngrok Tunnel (PID: $($pids.NgrokPid))..."
                Kill-ProcessTree -TargetPid $pids.NgrokPid
            }
        } catch { }
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    }
    Get-Process ngrok -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

    # 2. Don dep tien trinh Node Vinext tu file lock neu con ton tai
    if (Test-Path $VinextLock) {
        try {
            $lockData = Get-Content $VinextLock -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
            if ($lockData -and $lockData.pid -gt 4) {
                Write-Step "FE" "Dung tien trinh Node Vinext tu lock (PID: $($lockData.pid))..."
                Kill-ProcessTree -TargetPid $lockData.pid
            }
        } catch { }
        Remove-Item $VinextLock -Force -ErrorAction SilentlyContinue
        Write-Step "CLEAN" "Da xoa file khoa Vinext lock.json."
    }
    Get-Process workerd -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

    # 3. Giai phong port 8000 va 3000
    # Backend shutdown uses the recorded process ID above.
    Free-PortProcesses -Port 3000

    # 4. Dung Docker Neo4j neu duoc yeu cau
    Write-Step "DB" "Dung container Neo4j..."
    try {
        Push-Location $ProjectRoot
        docker compose stop neo4j 2>&1 | Out-Null
        Pop-Location
        Write-Success "Neo4j container da duoc tam dung an toan."
    } catch {
        Write-WarningMsg "Khong the goi docker compose hoac container chua chay."
    }

    Write-Success "Toan bo cac dich vu da duoc tat sach se."
}

if ($Stop) {
    Stop-AllServices
    exit 0
}

if ($Restart) {
    Stop-AllServices
    Start-Sleep -Seconds 2
}

if ($WithSandbox) { $NoNgrok = $true }
if (Get-NetTCPConnection -LocalPort $ApiPort -State Listen -ErrorAction SilentlyContinue) {
    throw "Port $ApiPort is occupied. Select a free port with -ApiPort (for example 8011)."
}

# --- BANNER ---
Write-Host @"
  ======================================================
     ____                           _       ____                 _
    |  _ \ ___  _ __ _ __ ___  _   _| | __ _|  _ \ __ _ _ __  __| |___
    | |_) / _ \| '__| '_ ` _ \| | | | |/ _` | |_) / _` | '_ \/ _` / __|
    |  __/ (_) | |  | | | | | | |_| | | (_| |  __/ (_| | |_) \__, \__ \
    |_|   \___/|_|  |_| |_| |_|\__,_|_|\__,_|_|   \__,_| .__/|___/|___/
                                                       |_|
                FORMULAGRAPH LAB - LOCAL RUNNER
  ======================================================
"@ -ForegroundColor Cyan

# --- 1. KIEM TRA VA KHOI TAO CAU HINH .ENV ---
Write-Header "1. Kiem tra cau hinh moi truong (.env)"

$envNeedsInit = $false
if (-not (Test-Path $EnvFile)) {
    $envNeedsInit = $true
} else {
    $envContent = Get-Content $EnvFile -Raw -ErrorAction SilentlyContinue
    if ([string]::IsNullOrWhiteSpace($envContent) -or ($envContent -match "replace-with-")) {
        $envNeedsInit = $true
    }
}

$targetGraphUrl = if ($NoNgrok) { "http://localhost:$ApiPort" } else { $PublicGraphUrl }

if ($envNeedsInit) {
    Write-Step "ENV" "Khoi tao file .env moi voi cac token bao mat ngau nhien..."
    $randomToken = "fg_token_" + (New-SecureHex -ByteCount 32)
    $cursorSecret = "fg_cursor_" + (New-SecureHex -ByteCount 32)
    $neo4jPassword = "fg_neo4j_" + (New-SecureHex -ByteCount 24)
    $devEnvContent = @"
# Web application
GRAPH_API_URL=$targetGraphUrl
GRAPH_API_SERVICE_TOKEN=$randomToken

# Python Graph API
APP_ENV=development
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=$neo4jPassword
OPENAI_API_KEY=
# Proposal generation is disabled until a model and operator-verified prices/caps are configured.
FGL_ENABLE_PROPOSALS=false
FGL_ENABLE_PROPOSAL_GENERATION=false
FGL_PROPOSAL_MODEL=
FGL_PROPOSAL_MAX_COST_USD=
FGL_PROPOSAL_DAILY_MAX_COST_USD=
FGL_PROPOSAL_INPUT_USD_PER_MILLION=
FGL_PROPOSAL_OUTPUT_USD_PER_MILLION=
FGL_PROPOSAL_MAX_OUTPUT_TOKENS=2000
SERVICE_TOKEN=$randomToken
SEARCH_CURSOR_SECRET=$cursorSecret
"@
    [IO.File]::WriteAllText($EnvFile, $devEnvContent, [Text.UTF8Encoding]::new($false))
    Write-Success "Da tao file .env hoan chinh voi GRAPH_API_URL=$targetGraphUrl."
} else {
    # Kiem tra bo sung cac bien con thieu
    $envContent = Get-Content $EnvFile -Raw -ErrorAction SilentlyContinue
    if ($envContent -and -not ($envContent -match "SEARCH_CURSOR_SECRET")) {
        $cursorSecret = "fg_cursor_" + (New-SecureHex -ByteCount 32)
        Add-Content -Path $EnvFile -Value "`nSEARCH_CURSOR_SECRET=$cursorSecret" -Encoding UTF8
        Write-Step "ENV" "Bo sung SEARCH_CURSOR_SECRET vao file .env."
    }

    # Add fail-closed provider defaults to older .env files without replacing operator values.
    $proposalDefaults = @(
        "FGL_ENABLE_PROPOSALS=false",
        "FGL_ENABLE_PROPOSAL_GENERATION=false",
        "FGL_PROPOSAL_MODEL=",
        "FGL_PROPOSAL_MAX_COST_USD=",
        "FGL_PROPOSAL_DAILY_MAX_COST_USD=",
        "FGL_PROPOSAL_INPUT_USD_PER_MILLION=",
        "FGL_PROPOSAL_OUTPUT_USD_PER_MILLION=",
        "FGL_PROPOSAL_MAX_OUTPUT_TOKENS=2000"
    )
    foreach ($proposalDefault in $proposalDefaults) {
        $proposalSetting = $proposalDefault.Split('=', 2)[0]
        if ($envContent -notmatch "(?m)^$([regex]::Escape($proposalSetting))=") {
            Add-Content -Path $EnvFile -Value $proposalDefault -Encoding UTF8
            $envContent += "`n$proposalDefault"
        }
    }

    # Dong bo GRAPH_API_URL voi Ngrok domain neu duoc bat (chi ghi khi thay doi de tranh Vite re-optimize)
    if ($envContent -notmatch "(?m)^GRAPH_API_URL=$([regex]::Escape($targetGraphUrl))\r?$" ) {
        $envLines = Get-Content -Path $EnvFile
        $hasUpdatedUrl = $false
        $newEnvLines = $envLines | ForEach-Object {
            if ($_ -match "^GRAPH_API_URL=") {
                $hasUpdatedUrl = $true
                "GRAPH_API_URL=$targetGraphUrl"
            } else {
                $_
            }
        }
        if (-not $hasUpdatedUrl) {
            $newEnvLines = @("GRAPH_API_URL=$targetGraphUrl") + $newEnvLines
        }
        [IO.File]::WriteAllLines($EnvFile, [string[]]$newEnvLines, [Text.UTF8Encoding]::new($false))
    }
    Write-Success "File .env da san sang voi GRAPH_API_URL=$targetGraphUrl."
}

# Doc bien moi truong tu file .env vao session hien tai
Get-Content $EnvFile | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
        $idx = $line.IndexOf("=")
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim()
        [System.Environment]::SetEnvironmentVariable($key, $val, [System.EnvironmentVariableTarget]::Process)
    }
}

# --- 2. KIEM TRA TIEN ICH HE THONG ---
Write-Header "2. Kiem tra cac cong cu phan mem (Prerequisites)"

# Kiem tra Node & npm
try {
    $nodeVersion = node --version 2>&1
    $npmVersion = npm --version 2>&1
    Write-Success "Node.js $nodeVersion | npm $npmVersion"
} catch {
    Write-ErrorMsg "Node.js hoac npm chua duoc cai dat tren he thong!"
    exit 1
}

# Kiem tra node_modules
if (-not (Test-Path (Join-Path $ProjectRoot "node_modules"))) {
    Write-Step "NPM" "Chua co thu muc node_modules. Dang chay 'npm install'..."
    Push-Location $ProjectRoot
    npm install
    Pop-Location
    Write-Success "npm install hoan tat."
} else {
    Write-Success "Frontend dependencies (node_modules) da san sang."
}

# Kiem tra Python va .venv
if (-not (Test-Path $VenvPython)) {
    Write-Step "PYTHON" "Chua tim thay .venv. Dang tao virtual environment..."
    python -m venv (Join-Path $ProjectRoot ".venv")
    Write-Step "PYTHON" "Cai dat Backend dependencies (FastAPI, Graphiti, lxml)..."
    & $VenvPython -m pip install -e "$ProjectRoot\services\graph-api[dev]"
    Write-Success ".venv duoc tao va cai dat thanh cong."
} else {
    Write-Success "Python Backend Virtualenv (.venv) da san sang."
}

# --- 3. KHOI DONG DATABASE (NEO4J) ---
Write-Header "3. Khoi dong Database (Neo4j Community 5.26)"

$dockerRunning = $false
$neo4jReady = $false

if (-not $NoDocker) {
    # Kiem tra Docker Daemon
    try {
        $null = docker info 2>&1
        if ($LASTEXITCODE -eq 0) {
            $dockerRunning = $true
        }
    } catch { }

    if (-not $dockerRunning) {
        Write-WarningMsg "Docker Desktop daemon hien chua chay."
        $dockerExe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
        if (Test-Path $dockerExe) {
            Write-Step "DOCKER" "Dang tu dong mo Docker Desktop..."
            Start-Process $dockerExe -WindowStyle Hidden
            Write-Host -NoNewline "  Dang cho Docker khoi dong"
            $maxWait = 40
            $waited = 0
            while ($waited -lt $maxWait) {
                Start-Sleep -Seconds 2
                $waited += 2
                Write-Host -NoNewline "."
                try {
                    $null = docker info 2>&1
                    if ($LASTEXITCODE -eq 0) {
                        $dockerRunning = $true
                        Write-Host " [Docker da chay!]" -ForegroundColor Green
                        break
                    }
                } catch { }
            }
            if (-not $dockerRunning) {
                Write-Host ""
                Write-WarningMsg "Docker chua khoi dong kip trong $maxWait giay."
            }
        }
    }

    if ($dockerRunning) {
        Write-Step "DOCKER" "Kiem tra container Neo4j qua Docker Compose..."
        Push-Location $ProjectRoot
        docker compose up -d neo4j 2>&1 | Out-Null
        Pop-Location

        $boltPortOpen = Wait-ForPort -Port 7687 -TimeoutSeconds 35 -ServiceName "Neo4j Bolt Socket (7687)"
        $neo4jHttpReady = Wait-ForHttp -Urls @("http://localhost:7474", "http://127.0.0.1:7474") -TimeoutSeconds 45 -ServiceName "Neo4j Engine (7474)"
        $neo4jReady = $boltPortOpen -and $neo4jHttpReady
        if ($neo4jReady) {
            Write-Success "Neo4j Database da san sang phuc vu!"
        } else {
            Write-WarningMsg "Neo4j chua phan hoi port 7687 kip thoi. Backend se khoi dong o che do phu hop."
        }
    } else {
        Write-WarningMsg "Khong ket noi duoc Docker. Chuyen sang che do Mock/Offline Graph (khong gay crash Backend)."
    }
} else {
    Write-WarningMsg "Che do -NoDocker duoc bat: Bo qua khoi dong Neo4j."
}

# --- 4. KHOI DONG BACKEND (FASTAPI) ---
Write-Header "4. Khoi dong Backend (FastAPI / Graph API)"


# Neu Neo4j khong chay, tat bien NEO4J_URI de FastAPI khong bi crash luc startup
if (-not $neo4jReady) {
    Write-Step "CONFIG" "Neo4j chua san sang. Thiet lap Backend chay offline (tranh loi ket noi gay tat app)..."
    [System.Environment]::SetEnvironmentVariable("NEO4J_URI", "offline", [System.EnvironmentVariableTarget]::Process)
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$beOutLog = Join-Path $LogDir "backend.stdout.log"
$beErrLog = Join-Path $LogDir "backend.stderr.log"
$appDir = Join-Path $ProjectRoot "services\graph-api"

# ponytail: direct Python execution for exact 1:1 PID tracking, ceiling: local dev runner. upgrade: Docker/Compose if multi-node deployment needed.
$apiArgs = if ($WithSandbox) {
    @("scripts/dev_sandbox.py", "--port", "$ApiPort")
} else {
    @("-m", "uvicorn", "app.main:app", "--app-dir", $appDir, "--reload", "--reload-dir", $appDir, "--host", "127.0.0.1", "--port", "$ApiPort")
}
$beProc = Start-Process -FilePath $VenvPython -ArgumentList $apiArgs -WorkingDirectory $ProjectRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $beOutLog -RedirectStandardError $beErrLog
Write-Success "Backend chay an truc tiep qua Python (PID: $($beProc.Id)); log: .logs\backend.*.log"

$beHealthUrls = @("http://127.0.0.1:$ApiPort/health", "http://localhost:$ApiPort/health")
$beReady = Wait-ForHttp -Urls $beHealthUrls -TimeoutSeconds $(if ($WithSandbox) { 300 } else { 45 }) -ServiceName "Backend API" -Process $beProc
if (-not $beReady) {
    Write-ErrorMsg "Backend API chua phan hoi tren port $ApiPort."
    Show-RecentLog -FilePath $beErrLog -LineCount 15
} else {
    Write-Success "Backend API da san sang phuc vu tai http://127.0.0.1:$ApiPort"
}

# --- 4.5. KHOI DONG NGROK PUBLIC HTTPS TUNNEL ---
$ngrokProc = $null
if (-not $NoNgrok) {
    Write-Header "4.5. Khoi dong Ngrok Public HTTPS Tunnel"
    Get-Process ngrok -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 300

    $ngrokOutLog = Join-Path $LogDir "ngrok.stdout.log"
    $ngrokErrLog = Join-Path $LogDir "ngrok.stderr.log"
    $hasNgrok = (Get-Command ngrok -ErrorAction SilentlyContinue) -ne $null
    if ($hasNgrok) {
        $ngrokProc = Start-Process ngrok -ArgumentList "http", "--domain=$NgrokDomain", "$ApiPort", "--log=stdout" -PassThru -WindowStyle Hidden -RedirectStandardOutput $ngrokOutLog -RedirectStandardError $ngrokErrLog
        Write-Success "Ngrok tunnel dang chay an (PID: $($ngrokProc.Id)); log: .logs\ngrok.*.log"
        Write-Success "Public Graph API Endpoint: $PublicGraphUrl"
    } else {
        Write-WarningMsg "Chua tim thay lenh 'ngrok' trong PATH. Bo qua khoi dong Ngrok tunnel."
    }
}

# --- 5. KHOI DONG FRONTEND (VINEXT / REACT 19) ---
Write-Header "5. Khoi dong Frontend (Vinext / React 19 RSC)"

$feReady = $false
$fePid = $null

# ponytail: reuse running healthy Frontend if port 3000 alive, ceiling: single-tenant dev, upgrade: explicit -Restart flag.
if (-not $Restart -and (Test-PortListening -Port 3000)) {
    if (Test-HttpEndpoint -Url "http://localhost:3000" -TimeoutSec 3) {
        $feReady = $true
        if (Test-Path $VinextLock) {
            try { $fePid = (Get-Content $VinextLock -Raw | ConvertFrom-Json).pid } catch { }
        }
        Write-Success "Frontend UI da san sang tu truoc tai http://localhost:3000 $(if ($fePid) { "(PID: $fePid)" }) (Bo qua khoi dong lai nho Vite HMR)."
    }
}

if (-not $feReady) {
    # Giai phong port 3000 neu dang bi chiem
    Free-PortProcesses -Port 3000
    Start-Sleep -Milliseconds 400

    # Don dep tien trinh cu tu file lock cua Vinext (tranh EADDRINUSE hoac lock collision)
    if (Test-Path $VinextLock) {
        try {
            $lockData = Get-Content $VinextLock -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
            if ($lockData -and $lockData.pid -gt 4) {
                Write-Step "LOCK" "Tien trinh Vinext cu dang ton tai (PID: $($lockData.pid)). Dang don dep..."
                Kill-ProcessTree -TargetPid $lockData.pid
            }
        } catch { }
        Remove-Item $VinextLock -Force -ErrorAction SilentlyContinue
        Write-Step "LOCK" "Da xoa file khoa cu .vinext/dev/lock.json."
    }
    Get-Process workerd -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

    $vinextCli = Join-Path $ProjectRoot "node_modules\vinext\dist\cli.js"
    $feOutLog = Join-Path $LogDir "frontend.stdout.log"
    $feErrLog = Join-Path $LogDir "frontend.stderr.log"

    # ponytail: direct Node execution with --unhandled-rejections=warn to prevent transient Miniflare/workerd socket ECONNRESET aborts during heavy optimizer runs, ceiling: local dev server. upgrade: production multi-worker deployment if serving external traffic.
    $nodeArgs = @("--unhandled-rejections=warn", $vinextCli, "dev", "--port", "3000")
    $feProc = Start-Process -FilePath "node" -ArgumentList $nodeArgs -WorkingDirectory $ProjectRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $feOutLog -RedirectStandardError $feErrLog
    $fePid = $feProc.Id
    Write-Success "Frontend chay an truc tiep qua Node (PID: $fePid); log: .logs\frontend.*.log"

    # Cho Frontend san sang (Fail-fast neu process crash, hien thi tien do optimizer neu cold-start)
    $feReady = Wait-ForPort -Port 3000 -TimeoutSeconds 240 -ServiceName "Frontend UI (Port 3000)" -Process $feProc -OutLogPath $feOutLog
    if (-not $feReady -and ($feProc -and $feProc.HasExited)) {
        Write-Step "RETRY" "Khoi dong lai Frontend (retry sau lan scan dependencies dau tien)..."
        Remove-Item $VinextLock -Force -ErrorAction SilentlyContinue
        $feProc = Start-Process -FilePath "node" -ArgumentList $nodeArgs -WorkingDirectory $ProjectRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $feOutLog -RedirectStandardError $feErrLog
        $fePid = $feProc.Id
        $feReady = Wait-ForPort -Port 3000 -TimeoutSeconds 120 -ServiceName "Frontend UI (Port 3000)" -Process $feProc -OutLogPath $feOutLog
    }
    if (-not $feReady) {
        Write-ErrorMsg "Frontend UI chua mo port 3000 sau thoi gian cho hoac da bi ngat."
        Show-RecentLog -FilePath $feErrLog -LineCount 10
        Show-RecentLog -FilePath $feOutLog -LineCount 10
    } else {
        Write-Success "Frontend UI da san sang tai http://localhost:3000"
    }
}

# Luu thong tin PID de Stop
$pidData = @{
    BackendPid  = $beProc.Id
    FrontendPid = if ($feProc) { $feProc.Id } else { $fePid }
    NgrokPid    = if ($ngrokProc) { $ngrokProc.Id } else { $null }
    StartedAt   = (Get-Date).ToString("o")
} | ConvertTo-Json
Set-Content -Path $PidFile -Value $pidData -Encoding UTF8

# --- 6. DASHBOARD TRUY CAP ---
if (-not $beReady) {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$ApiPort/health" -UseBasicParsing -TimeoutSec 2 -ErrorAction SilentlyContinue
        if ($resp -and $resp.StatusCode -eq 200) { $beReady = $true }
    } catch { }
}
if (-not $feReady -and (Test-PortListening -Port 3000)) { $feReady = $true }
Write-Header "TONG HOP CAC DICH VU FORMULAGRAPH LAB"

Write-Host "  +-----------------------------------------------------------------------------------------+" -ForegroundColor DarkGreen
Write-Host "  | SERVICE            | URL / DIA CHI                                    | TRANG THAI     |" -ForegroundColor DarkGreen
Write-Host "  +-----------------------------------------------------------------------------------------+" -ForegroundColor DarkGreen
if ($feReady) {
Write-Host "  | Frontend UI        | http://localhost:3000                            | [Running]      |" -ForegroundColor Green
} else {
Write-Host "  | Frontend UI        | http://localhost:3000                            | [Failed/Starting]|" -ForegroundColor Red
}
if ($beReady) {
Write-Host "  | Backend API (Local)| http://localhost:$ApiPort                            | [Running]      |" -ForegroundColor Cyan
Write-Host "  | API Swagger (Local)| http://localhost:$ApiPort/docs                       | [Running]      |" -ForegroundColor Cyan
} else {
Write-Host "  | Backend API (Local)| http://localhost:$ApiPort                            | [Failed/Starting]|" -ForegroundColor Red
}
if (-not $NoNgrok) {
Write-Host "  | Public Graph HTTPS | $PublicGraphUrl        | [Running]      |" -ForegroundColor Magenta
Write-Host "  | Public Swagger Doc | $PublicGraphUrl/docs   | [Running]      |" -ForegroundColor Magenta
}
if ($neo4jReady) {
Write-Host "  | Neo4j Web Browser  | http://localhost:7474                            | [Running]      |" -ForegroundColor Yellow
Write-Host "  | Neo4j Bolt Port    | bolt://localhost:7687                            | [Running]      |" -ForegroundColor Yellow
} else {
Write-Host "  | Neo4j Graph DB     | (Chua bat / Che do Offline FE)                   | [Skipped]      |" -ForegroundColor DarkGray
}
Write-Host "  +-----------------------------------------------------------------------------------------+" -ForegroundColor DarkGreen
Write-Host ""
Write-Host "  [TIP] Thong tin nhay cam duoc tao ngau nhien trong file .env (khong commit)." -ForegroundColor Gray
Write-Host "  [TIP] Frontend va Backend chay nen; xem log trong thu muc .logs." -ForegroundColor Gray
Write-Host ""

# --- 7. RESILIENT MONITOR LOOP ---
Write-Host "==========================================================================" -ForegroundColor DarkCyan
Write-Host "  He thong dang giam sat cac tien trinh nen (Nhan Ctrl+C de dung):" -ForegroundColor White
Write-Host "    [O] : Mo Frontend tren trinh duyet" -ForegroundColor Yellow
Write-Host "    [D] : Mo Local Swagger Docs (localhost:$ApiPort/docs)" -ForegroundColor Cyan
if (-not $NoNgrok) {
Write-Host "    [G] : Mo Public Swagger Docs ($PublicGraphUrl/docs)" -ForegroundColor Magenta
}
Write-Host "    [N] : Mo Neo4j Browser" -ForegroundColor Yellow
Write-Host "    [Q] : DUNG TOAN BO cac dich vu (FE, BE, DB, Ngrok) va thoat" -ForegroundColor Red
Write-Host "==========================================================================" -ForegroundColor DarkCyan
Write-Host ""

# Kiem tra xem console co ho tro doc phim tu ban phim khong (tranh crash trong IDE/Non-interactive shell)
$canReadKey = $false
try {
    $canReadKey = [System.Console]::KeyAvailable -ne $null
} catch {
    $canReadKey = $false
}

$lastHealthCheck = [System.Diagnostics.Stopwatch]::StartNew()
$beReportedDead = $false
$feReportedDead = $false

while ($true) {
    # 1. Xu ly ban phim neu co ho tro console tuong tac
    if ($canReadKey) {
        try {
            if ([System.Console]::KeyAvailable) {
                $key = [System.Console]::ReadKey($true).Key
                switch ($key) {
                    "O" {
                        Write-Host "Dang mo Frontend tren trinh duyet..." -ForegroundColor Green
                        Start-Process "http://localhost:3000"
                    }
                    "D" {
                        Write-Host "Dang mo Swagger API Docs..." -ForegroundColor Cyan
                        Start-Process "http://localhost:$ApiPort/docs"
                    }
                    "G" {
                        Write-Host "Dang mo Public Swagger Docs..." -ForegroundColor Magenta
                        Start-Process "$PublicGraphUrl/docs"
                    }
                    "N" {
                        Write-Host "Dang mo Neo4j Browser..." -ForegroundColor Yellow
                        Start-Process "http://localhost:7474"
                    }
                    "Q" {
                        Write-Host "`nBan da yeu cau dung tat ca dich vu..." -ForegroundColor Red
                        Stop-AllServices
                        exit 0
                    }
                }
            }
        } catch {
            $canReadKey = $false
        }
    }

    # 2. Dinh ky kiem tra xem process Backend va Frontend co bi crash bat thuong khong
    if ($lastHealthCheck.Elapsed.TotalSeconds -gt 5) {
        $lastHealthCheck.Restart()
        if ($beProc -and $beProc.HasExited -and -not $beReportedDead) {
            $beReportedDead = $true
            Write-ErrorMsg "Backend API dot ngot dung! (ExitCode: $($beProc.ExitCode))"
            Show-RecentLog -FilePath $beErrLog -LineCount 10
        }
        if ($feProc -and $feProc.HasExited -and -not $feReportedDead) {
            $feReportedDead = $true
            Write-ErrorMsg "Frontend UI dot ngot dung! (ExitCode: $($feProc.ExitCode))"
            Show-RecentLog -FilePath $feErrLog -LineCount 10
        }
    }

    Start-Sleep -Milliseconds 400
}
