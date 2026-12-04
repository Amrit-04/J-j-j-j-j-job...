Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $PythonExe)) {
    Write-Error "[!] Virtualenv Python not found at $PythonExe."
    exit 1
}

Push-Location $ProjectRoot
try {
    & $PythonExe -m job_radar.cli dossier config
    Write-Output "[OK] Local CA, SAN server certificate, bearer token, and Dossier portal config generated."
}
finally {
    Pop-Location
}
exit 0
