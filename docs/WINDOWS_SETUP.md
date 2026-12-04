# Windows 11 Setup, Startup Scheduling & Secret ACLs

Job Radar runs natively on **Windows 11** with Python 3.12 and Windows Task Scheduler. No Docker, WSL2, or permanent background daemon is required for Job Radar itself.

## 1. Prerequisites & Installation

- Windows 11 (64-bit)
- Python 3.12 (`uv` or `python.org` Python 3.12)
- PowerShell 5.1+

```powershell
# From the repository root
uv venv --python 3.12 .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\job-radar.exe status
```

## 2. Normal User-Level Startup Scheduling (`09:00 AM IST`)

Job Radar uses a normal user-level **AtLogOn** Windows Task Scheduler task (`InteractiveToken`, `LeastPrivilege`):
- It does **not** require administrator privileges or a stored Windows password.
- Because a normal user-level interactive task runs after user login, it starts at the **first user logon after a qualifying boot** (it does not run pre-login).
- Job Radar evaluates the **actual OS boot timestamp** via `psutil.boot_time()` converted to `Asia/Kolkata`:

| Actual Windows Boot Time (IST) | Action |
|---|---|
| 07:00 AM | Skip |
| 08:45 AM (even if user logs in at 10:30 AM) | Skip |
| 09:00 AM | Scan after first user logon |
| 10:30 AM | Scan after first user logon |
| 02:00 PM after an attempt already ran today | Skip |
| 08:00 PM without today's attempt | Scan after first user logon |
| Laptop remained running from yesterday | Skip |
| Following day, qualifying boot | Scan once |

### Bounded Network Readiness Retries

The Task Scheduler configuration does **not** set `RunOnlyIfNetworkAvailable`. Instead, `job-radar startup` performs a bounded outbound TCP readiness probe (`network_check_host`, `network_check_port`, `network_check_retries: 3`, `network_check_delay_seconds: 5.0`, `network_check_timeout_seconds: 3.0` in `config/settings.yaml`):
- If connectivity settles within retries, the scan runs normally.
- If connectivity remains unavailable after all retries, Job Radar records `status = "network_unavailable"` with `counts_as_daily_attempt = 1` in `scan_runs`, logs the failure, and exits cleanly with code `4`—preventing infinite reboot retry loops.

### Persistent Headless Logs

Even when launched via `pythonw.exe` without a console window, `job-radar startup` redirects `stdout`, `stderr`, and unhandled exceptions to:
- `%LOCALAPPDATA%\JobRadar\logs\startup.log`
- `%LOCALAPPDATA%\JobRadar\logs\job_radar.log`

### Install & Uninstall Task Scheduler Job

```powershell
.\.venv\Scripts\job-radar.exe install-startup
# Uninstall anytime:
.\.venv\Scripts\job-radar.exe uninstall-startup
```

Template XML is also provided in `task-scheduler/job-radar-task.xml`.

## 3. Windows ACL Hardening for Secrets & Private Keys

Sensitive artifacts under `%LOCALAPPDATA%\JobRadar\` are restricted dynamically to the current Windows user SID (plus `SYSTEM`) with inheritance disabled (`/inheritance:r` via `icacls`):
- `%LOCALAPPDATA%\JobRadar\secrets\` and `dossier_feed_token.txt`
- `%LOCALAPPDATA%\JobRadar\certs\job-radar-ca.key`
- `%LOCALAPPDATA%\JobRadar\certs\job-radar-server.key`

Both `get_dossier_token()` and the HTTPS server verify ACLs before reading private keys or tokens and fail safely with `PermissionError` / `InsecureSecretError` if permissive principals (`Everyone`, `Users`, `Authenticated Users`) or inherited ACEs are detected.

## 4. Data Storage

- Default path: `%LOCALAPPDATA%\JobRadar\`
- Override via environment variable: `JOB_RADAR_HOME`
