# 生成 evidence/ 下的原始输出；需要标准 libpq 环境变量 PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE（见 README）。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }
$evidence = Join-Path $root "evidence"
New-Item -ItemType Directory -Force -Path $evidence | Out-Null

function Invoke-Evidence {
    param([string]$Name, [string[]]$Arguments)
    $log = Join-Path $evidence "$Name.log"
    $env:TAXONOMY_ALLOW_RESET = if ($Name -eq "01-reset-schema") { "1" } else { "0" }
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
Invoke-Evidence '03-pytest' @('-m', 'pytest', '-v')
Invoke-Evidence '04-coverage' @('-m', 'pytest', '-q', '--cov=app', '--cov-report=term-missing')
Invoke-Evidence '05-ac-states' @('scripts/ac_report.py')
$env:TAXONOMY_DEPS_VENV = if (Test-Path (Join-Path $root ".venv")) { (Get-Item (Join-Path $root ".venv")).Target -join '' } else { '' }
Invoke-Evidence '06-sanitize-paths' @('scripts/sanitize_evidence.py')
Invoke-Evidence '07-offline-selfcheck' @('scripts/selfcheck_offline.py')
Write-Host 'ALL EVIDENCE COMMANDS PASSED'
