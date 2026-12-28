param([string]$Python)

$contact = [Environment]::GetEnvironmentVariable('NCBI_EMAIL', 'User')
if ([string]::IsNullOrWhiteSpace($contact)) {
    exit 12
}
$env:NCBI_EMAIL = $contact
& $Python (Join-Path $PSScriptRoot 'start_ai.py')
exit $LASTEXITCODE
