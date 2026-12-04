Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$TaskName = "JobRadarDailyStartup"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
}
if (-not (Test-Path $PythonExe)) {
    Write-Error "[!] Virtualenv Python not found at $PythonExe. Create .venv first."
    exit 1
}

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
Write-Output "[i] Registering user-level Task Scheduler job '$TaskName' for '$CurrentUser'..."

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "-m job_radar.cli startup" `
    -WorkingDirectory $ProjectRoot

# Normal user-level task runs on first user logon after a qualifying boot.
# Job Radar evaluates the actual OS boot timestamp via psutil.boot_time()
# and manages network readiness retries internally (no RunOnlyIfNetworkAvailable gate).
$LogonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser
$LogonTrigger.Delay = "PT15S"

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 20)

$Principal = New-ScheduledTaskPrincipal `
    -UserId $CurrentUser `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger @($LogonTrigger) `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Job Radar user-logon daily startup check (evaluates actual OS boot time >= 09:00 AM IST; logs to %LOCALAPPDATA%\JobRadar\logs\startup.log)." `
    -Force | Out-Null

Write-Output "[OK] Registered '$TaskName' with AtLogOn trigger (InteractiveToken, LeastPrivilege)."
Write-Output "[i] Note: Runs at first user logon after boot; checks actual OS boot time and logs to %LOCALAPPDATA%\JobRadar\logs\startup.log."
exit 0
