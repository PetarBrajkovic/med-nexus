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

if (!(Test-Path "$PSScriptRoot\frontend\dist\index.html")) { throw 'Build frontend first: npm run build in frontend' }
if ((Get-Service MySQL84).Status -ne 'Running') {
    try { Start-Service MySQL84 }
    catch { throw 'Run Start-Service MySQL84 in administrator PowerShell, then try again.' }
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
try {
    Start-Local qdrant $Qdrant (Split-Path $Qdrant) 6333 healthz | Out-Null
    $env:NCBI_EMAIL = $contact
    $python = Start-Local python "$ai\.venv\Scripts\python.exe" $ai 8000 health @('-m','app')
    if (!$python.qdrant) { throw 'Python cannot reach Qdrant.' }
    $api = Start-Local backend "$rust\target\debug\backend.exe" $rust 3000 api/health
    if (!$api.db -or !$api.ai) { throw 'Rust cannot reach MySQL or Python.' }
    Write-Host 'MedNexus ready: http://127.0.0.1:3000'
} catch {
    if ($started) { & "$PSScriptRoot\stop.ps1" -Names $started }
    throw
}
