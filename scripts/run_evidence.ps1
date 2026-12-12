# Regenerate evidence/*.log; requires libpq env vars PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE (see README).
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$env:APP_ENV = 'test'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }
$evidence = Join-Path $root 'evidence'
New-Item -ItemType Directory -Force -Path $evidence | Out-Null

function Invoke-Evidence {
    param([string]$Name, [string[]]$Arguments)
    $log = Join-Path $evidence "$Name.log"
    $env:TAXONOMY_ALLOW_RESET = if ($Name -eq '01-reset-schema') { '1' } else { '0' }
    $quoted = ($Arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $line = '"' + $python + '" ' + $quoted + ' > "' + $log + '" 2>&1'
    cmd /c $line | Out-Null
    $exit = $LASTEXITCODE
    Add-Content -Path $log -Value "EXIT_CODE=$exit" -Encoding utf8
    Write-Host ("{0}: exit {1}" -f $Name, $exit)
    if ($exit -ne 0) { exit $exit }
}

Invoke-Evidence '00-postgres-version' @('scripts/db_version.py')
Invoke-Evidence '01-reset-schema' @('scripts/reset_test_schema.py')
Invoke-Evidence '02-alembic-upgrade' @('-m', 'alembic', 'upgrade', 'head')
Invoke-Evidence '03-pytest' @('-m', 'pytest', '-q', '-m', 'pg')
Invoke-Evidence '04-coverage' @('-m', 'pytest', '-q', '--cov=app', '--cov-report=term-missing')
Invoke-Evidence '05-ac-states' @('scripts/ac_report.py')
Invoke-Evidence '10-demo-offline' @('scripts/demo_offline.py')

# 09 runs before sanitizing so its log is included in 06 and 08.
# It deliberately clears every database variable to prove the offline path needs no PostgreSQL.
$offlineLog = Join-Path $evidence '09-offline-api.log'
$dbVars = @('PGHOST','PGPORT','PGUSER','PGPASSWORD','PGDATABASE','DATABASE_URL','TAXONOMY_DATABASE_URL','PG16_HOST','PG16_PORT','PG16_USER','PG16_PASSWORD','PG16_DB')
$saved = @{}
foreach ($name in $dbVars) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
    Remove-Item -Path ('Env:' + $name) -ErrorAction SilentlyContinue
}
$offlineLine = '"' + $python + '" -m pytest -q -m offline > "' + $offlineLog + '" 2>&1'
cmd /c $offlineLine | Out-Null
$offlineExit = $LASTEXITCODE
foreach ($name in $dbVars) {
    if ($null -ne $saved[$name]) { Set-Item -Path ('Env:' + $name) -Value $saved[$name] }
}
Add-Content -Path $offlineLog -Value "EXIT_CODE=$offlineExit" -Encoding utf8
Write-Host ("09-offline-api: exit {0}" -f $offlineExit)
if ($offlineExit -ne 0) { exit 9 }

$env:TAXONOMY_DEPS_VENV = if (Test-Path (Join-Path $root '.venv')) { (Get-Item (Join-Path $root '.venv')).Target -join '' } else { '' }
Invoke-Evidence '06-sanitize-paths' @('scripts/sanitize_evidence.py')
Invoke-Evidence '07-offline-selfcheck' @('scripts/selfcheck_offline.py')
# 08: evidence must not carry passwords / DSNs / hosts / tracebacks. git grep exits 1 when nothing matches.
$scanLog = Join-Path $evidence '08-secret-scan.log'
$pattern = 'password|PGPASSWORD|postgresql\+psycopg|8\.137\.|traceback'
$scanCmd = 'git grep -n -i -E "' + $pattern + '" -- evidence ":!evidence/08-secret-scan.log"'
Set-Content -Path $scanLog -Value ('$ ' + $scanCmd + '   # exit 1 = no matches') -Encoding ascii
cmd /c ($scanCmd + ' >> "' + $scanLog + '" 2>&1')
$scanExit = $LASTEXITCODE
Add-Content -Path $scanLog -Value "EXIT_CODE=$scanExit" -Encoding ascii
Write-Host ("08-secret-scan: exit {0}" -f $scanExit)
if ($scanExit -ne 1) { exit 9 }
Write-Host 'ALL EVIDENCE COMMANDS PASSED'
