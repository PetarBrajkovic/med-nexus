param([Parameter(Mandatory = $true)][string]$Python)

$contact = [Environment]::GetEnvironmentVariable('NCBI_EMAIL', 'User')
if ([string]::IsNullOrWhiteSpace($contact)) {
    exit 12
}
$env:NCBI_EMAIL = $contact
& $Python -m app
exit $LASTEXITCODE
