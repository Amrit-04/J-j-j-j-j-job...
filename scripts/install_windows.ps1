Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
& (Join-Path $ScriptDir "generate_local_certificate.ps1")
& (Join-Path $ScriptDir "install_startup.ps1")

Write-Output "[i] Note: To allow Docker/LAN access to the Dossier HTTPS feed on TCP 8443 without exposing the dashboard (8765), you may optionally add a scoped Windows Firewall rule in an elevated shell:"
Write-Output "    New-NetFirewallRule -DisplayName 'JobRadar Dossier Feed (HTTPS 8443)' -Direction Inbound -Protocol TCP -LocalPort 8443 -Profile Private -Action Allow"
exit 0
