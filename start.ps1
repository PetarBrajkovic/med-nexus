param([string]$Qdrant = 'C:\Aplikacije\qdrant-x86_64-pc-windows-msvc\qdrant.exe')

$ErrorActionPreference = 'Stop'
$run = "$PSScriptRoot\data\run"
New-Item -ItemType Directory -Force $run | Out-Null
$started = @()

function Start-Local($name, $exe, $folder, $port, $endpoint, $arguments = @()) {
    $listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
    if ($listener) {
        $owner = Get-Process -Id $listener.OwningProcess
        $reuse = $name -eq 'qdrant' -and $owner.Path -eq $exe
        $file = "$run\$name.pid"
        if ($name -ne 'qdrant' -and (Test-Path $file)) {
            $number, $ticks = (Get-Content $file -Raw).Trim().Split(' ')
            $launcher = Get-Process -Id $number -ErrorAction SilentlyContinue
            if ($launcher -and $launcher.Path -eq $exe -and $launcher.StartTime.Ticks -eq [long]$ticks) {
                $reuse = $owner.Id -eq $launcher.Id
                if (!$reuse -and $name -eq 'python' -and $owner.ProcessName -eq 'python') {
                    $child = Get-CimInstance Win32_Process -Filter "ProcessId=$($owner.Id)"
                    $reuse = $child.ParentProcessId -eq $launcher.Id
                }
            }
        }
        if (!$reuse -or @($listener).Count -ne 1 -or $listener.LocalAddress -ne '127.0.0.1') {
            throw "Port $port is busy. Cannot verify it belongs to this MedNexus setup."
        }
        Write-Host "Using existing $name on $port"
    } else {
        $options = @{
            FilePath = $exe
            WorkingDirectory = $folder
            WindowStyle = 'Hidden'
            RedirectStandardOutput = "$run\$name.log"
            RedirectStandardError = "$run\$name.err.log"
            PassThru = $true
        }
        if ($arguments) { $options.ArgumentList = $arguments }
        $process = Start-Process @options
        "$($process.Id) $($process.StartTime.Ticks)" | Set-Content "$run\$name.pid"
        $script:started += $name
    }
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline) {
        if (!$listener -and $process.HasExited) { break }
        try {
            $health = Invoke-RestMethod "http://127.0.0.1:$port/$endpoint" -TimeoutSec 4
            Write-Host "$name ready on $port"
            return $health
        } catch { Start-Sleep -Milliseconds 500 }
    }
    throw "$name did not start. See $run\$name.err.log and $run\$name.log"
}

function Build-App {
    Push-Location "$PSScriptRoot\frontend"
    try {
        $stamp = 'node_modules\.mednexus-lock'
        $hash = (Get-FileHash package-lock.json).Hash
        if (!(Test-Path $stamp) -or (Get-Content $stamp) -ne $hash) {
            npm.cmd ci --no-audit --no-fund
            if ($LASTEXITCODE) { throw 'Frontend dependency installation failed.' }
            Set-Content $stamp $hash
        }
        npm.cmd run build
        if ($LASTEXITCODE) { throw 'Frontend build failed.' }
    } finally { Pop-Location }

    & "$PSScriptRoot\stop.ps1" -Names backend,python
    Push-Location $ai
    try {
        $exe = '.\.venv\Scripts\python.exe'
        if (!(Test-Path $exe)) {
            py.exe -3.14 -m venv .venv
            if ($LASTEXITCODE) { throw 'Python environment creation failed.' }
        }
        & $exe -m pip install --disable-pip-version-check --only-binary=:all: -q -r requirements.txt
        if ($LASTEXITCODE) { throw 'Python dependency installation failed.' }
    } finally { Pop-Location }

    Push-Location $rust
    try {
        $env:SQLX_OFFLINE = 'true'
        cargo.exe build --locked
        if ($LASTEXITCODE) { throw 'Backend build failed.' }
    } finally { Pop-Location }
}

function Start-Ollama {
    $app = "$env:LOCALAPPDATA\Programs\Ollama\ollama app.exe"
    try {
        Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 2 | Out-Null
    } catch {
        if (!(Test-Path $app)) { return }
        try { Start-Process $app } catch { Write-Warning $_; return }
        for ($i = 0; $i -lt 10; $i++) {
            Start-Sleep -Seconds 1
            try {
                Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 2 | Out-Null
                return
            } catch { continue }
        }
    }
}

if ((Get-Service MySQL84).Status -ne 'Running') {
    try { Start-Service MySQL84 }
    catch {
        Write-Host 'Approve the Windows prompt to start MySQL84.'
        $mysql = Start-Process "$PSHOME\powershell.exe" -Verb RunAs -Wait -PassThru `
            -ArgumentList '-NoProfile -Command "Start-Service MySQL84 -ErrorAction Stop"'
        if ($mysql.ExitCode -or (Get-Service MySQL84).Status -ne 'Running') {
            throw 'Could not start MySQL84.'
        }
    }
}
$env:QDRANT__SERVICE__HOST = '127.0.0.1'
$env:QDRANT_URL = 'http://127.0.0.1:6333'
$env:AI_HOST = '127.0.0.1'
$env:AI_PORT = '8000'
$env:PYTHON_URL = 'http://127.0.0.1:8000'
$env:BIND_ADDR = '127.0.0.1:3000'
$ai = "$PSScriptRoot\ai-service"
$rust = "$PSScriptRoot\backend"
$contact = [Environment]::GetEnvironmentVariable('NCBI_EMAIL', 'User')
if ([string]::IsNullOrWhiteSpace($contact)) { throw 'Set NCBI_EMAIL in Windows User environment variables.' }
Build-App
Start-Ollama
try {
    Start-Local qdrant $Qdrant (Split-Path $Qdrant) 6333 healthz | Out-Null
    $env:NCBI_EMAIL = $contact
    $python = Start-Local python "$ai\.venv\Scripts\python.exe" $ai 8000 health @('-m','app')
    if (!$python.qdrant) { throw 'Python cannot reach Qdrant.' }
    if (!$python.ollama) {
        Write-Warning 'Search only: start Ollama to enable answers.'
    } elseif (!$python.ollama_model_ready) {
        Write-Warning 'Search only: Ollama needs the medgemma2:e4b-q4_K_M model.'
    }
    $api = Start-Local backend "$rust\target\debug\backend.exe" $rust 3000 api/health
    if (!$api.db -or !$api.ai) { throw 'Rust cannot reach MySQL or Python.' }
    Write-Host 'MedNexus ready: http://127.0.0.1:3000'
} catch {
    if ($started) { & "$PSScriptRoot\stop.ps1" -Names $started }
    throw
}
