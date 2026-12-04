# Job Radar

**A self-hosted Indian job discovery engine with native Dossier integration for Windows 11.**

Job Radar discovers public Indian technology job opportunities from verified ATS boards (Greenhouse, Lever, Ashby), `robots.txt`-compliant Schema.org career pages, RSS/Atom feeds, and manually imported `.eml` job-alert emails. It normalizes, deduplicates, filters for India & 0–3 year eligibility, scores postings deterministically across three career profiles (SDE/Backend, AI/ML, Data Science/Quant), exposes a local FastAPI dashboard, and serves an authenticated HTTPS RSS feed for Dossier.

## Quick Start (Windows 11)

```powershell
cd C:\Users\amrit\.gemini\antigravity\scratch\job-radar

# 1. Check status & initialize SQLite database (%LOCALAPPDATA%\JobRadar\job_radar.db)
.\.venv\Scripts\job-radar.exe status

# 2. Generate Dossier portal config, local CA/TLS cert, and bearer token
.\.venv\Scripts\job-radar.exe dossier config

# 3. Run a live scan across verified Indian/India-hiring company boards
.\.venv\Scripts\job-radar.exe scan

# 4. Launch the local dashboard (http://127.0.0.1:8765) + Dossier HTTPS feed (https://0.0.0.0:8443)
.\.venv\Scripts\job-radar.exe dashboard
```

## CLI Reference

- `job-radar startup` — Boot-time-gated daily scan (`Asia/Kolkata` >= 09:00 AM, 1 attempt/day)
- `job-radar scan [--force]` — Manual scan across all enabled boards
- `job-radar status` — Show storage paths, counts, and last scan status
- `job-radar sources` — List configured company boards
- `job-radar sources validate` — Health-check all enabled public boards
- `job-radar import-emails <path>` — Import `.eml` job-alert emails from portals without public APIs
- `job-radar dashboard` — Run local dashboard (`127.0.0.1:8765`) and Dossier HTTPS feed (`8443`)
- `job-radar export --format csv|json|rss|atom` — Export normalized job postings
- `job-radar dossier status|config|test` — Manage and verify Dossier integration
- `job-radar install-startup` / `uninstall-startup` — Manage Windows Task Scheduler job

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Sources & Indian Portal Feasibility](docs/SOURCES.md)
- [Windows 11 Setup & Scheduling](docs/WINDOWS_SETUP.md)
- [Database Schema & Deduplication](docs/DATABASE.md)
- [Dossier Integration](docs/DOSSIER_INTEGRATION.md)
