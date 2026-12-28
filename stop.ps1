param([string[]]$Names = @('backend', 'python', 'qdrant'))

$ErrorActionPreference = 'Stop'
foreach ($name in 'backend', 'python', 'qdrant') {
    $file = "$PSScriptRoot\data\run\$name.pid"
    if ($name -notin $Names -or !(Test-Path $file)) { continue }
    $number, $ticks = (Get-Content $file -Raw).Trim().Split(' ')
    $process = Get-Process -Id $number -ErrorAction SilentlyContinue
    if ($process -and $process.ProcessName -eq $name -and $process.StartTime.Ticks -eq [long]$ticks) {
        taskkill.exe /PID $number /T /F | Out-Null
        if ($LASTEXITCODE) { throw "Could not stop $name" }
        Write-Host "Stopped $name"
    }
    Remove-Item $file
}
Write-Host 'MySQL and independently started services were left running.'
