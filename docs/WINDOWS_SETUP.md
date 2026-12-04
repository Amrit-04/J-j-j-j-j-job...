# Windows 11 Setup & Startup Scheduling Guide

Job Radar is built natively for **Windows 11** using Python 3.12 and Windows Task Scheduler. No Docker, WSL2, or permanent background daemon is required.

## 1. Prerequisites

- Windows 11 (64-bit)
- Python 3.12 (`uv` or `python.org` Python 3.12)
- PowerShell 5.1+

## 2. Installation

```powershell
cd C:\Users\amrit\.gemini\antigravity\scratch\job-radar
uv venv --python 3.12 .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Verify the CLI:

```powershell
.\.venv\Scripts\job-radar.exe status
```

## 3. Startup-Triggered Daily Scheduling (`09:00 AM IST`)

Job Radar evaluates the **actual OS boot timestamp** via `psutil.boot_time()` converted to `Asia/Kolkata`:

| Windows Boot Time (IST) | Action |
|---|---|
| 07:00 AM | Skip scanning |
| 08:45 AM (even if user logs in at 10:30 AM) | Skip scanning |
| 09:00 AM | Scan once |
| 10:30 AM | Scan once |
| 02:00 PM after a scan already ran today | Skip scanning |
| 08:00 PM without today's scan | Scan once |
| Following day at 10:00 AM | Scan once |
| Running continuously since yesterday's boot | Skip scanning |

### Install Task Scheduler Job (Normal User Permissions)

```powershell
.\.venv\Scripts\job-radar.exe install-startup
# Or directly:
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_startup.ps1
```

This registers `\JobRadarDailyStartup` using `InteractiveToken` (`LeastPrivilege` — no stored Windows password required). When executed without elevation, Windows registers the current-user `LogonTrigger` (which still checks actual OS boot time via `psutil.boot_time()`); when run elevated, it registers both `BootTrigger` and `LogonTrigger`.

A template XML export is also provided in `task-scheduler/job-radar-task.xml`.

### Uninstall Task Scheduler Job

```powershell
.\.venv\Scripts\job-radar.exe uninstall-startup
```

## 4. Manual Scans & Dashboard

Run a manual scan anytime (ignores the 9 AM boot gate while still acquiring the exclusive `ProcessLock`):

```powershell
.\.venv\Scripts\job-radar.exe scan
.\.venv\Scripts\job-radar.exe scan --force
```

Launch the local dashboard (`http://127.0.0.1:8765`) and Dossier HTTPS feed (`https://0.0.0.0:8443`):

```powershell
.\.venv\Scripts\job-radar.exe dashboard
```

## 5. Data Storage

- Default path: `%LOCALAPPDATA%\JobRadar\`
- Override via environment variable: `JOB_RADAR_HOME`
