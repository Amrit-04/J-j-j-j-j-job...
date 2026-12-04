Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$TaskName = "JobRadarDailyStartup"
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "[OK] Unregistered scheduled task '$TaskName'."
} else {
    Write-Output "[i] Scheduled task '$TaskName' is not currently registered."
}
exit 0
