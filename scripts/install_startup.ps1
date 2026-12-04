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
Write-Output "[i] Registering Task Scheduler job '$TaskName' for user '$CurrentUser'..."

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "-m job_radar.cli startup" `
    -WorkingDirectory $ProjectRoot

$LogonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser
$LogonTrigger.Delay = "PT15S"

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 20) `
    -RunOnlyIfNetworkAvailable

$Principal = New-ScheduledTaskPrincipal `
    -UserId $CurrentUser `
    -LogonType Interactive `
    -RunLevel Limited

$RegisteredWithBoot = $false
try {
    $BootTrigger = New-ScheduledTaskTrigger -AtStartup
    $BootTrigger.Delay = "PT30S"
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $Action `
        -Trigger @($LogonTrigger, $BootTrigger) `
        -Settings $Settings `
        -Principal $Principal `
        -Description "Job Radar startup-triggered daily scan (first boot >= 09:00 AM IST)." `
        -Force | Out-Null
    $RegisteredWithBoot = $true
}
catch {
    Write-Output "[*] Boot trigger requires elevation; registering current-user Logon trigger (still evaluates actual OS boot time via psutil.boot_time())."
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $Action `
        -Trigger @($LogonTrigger) `
        -Settings $Settings `
        -Principal $Principal `
        -Description "Job Radar startup-triggered daily scan (first boot >= 09:00 AM IST)." `
        -Force | Out-Null
}

if ($RegisteredWithBoot) {
    Write-Output "[OK] Registered '$TaskName' with Boot + Logon triggers (normal user InteractiveToken)."
} else {
    Write-Output "[OK] Registered '$TaskName' with Logon trigger (normal user InteractiveToken)."
}
exit 0
