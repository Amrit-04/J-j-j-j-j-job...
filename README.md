# Job Radar

**A self-hosted Indian job discovery engine with native Dossier integration for Windows 11.**

Job Radar discovers public Indian technology job opportunities from verified ATS boards (Greenhouse, Lever, Ashby), `robots.txt`-compliant Schema.org career pages, RSS/Atom feeds, and manually imported `.eml` job-alert emails. It normalizes, deduplicates, filters conservatively for India & 0–3 year eligibility, scores postings deterministically across three career profiles (SDE/Backend, AI/ML, Data Science/Quant), exposes a localhost dashboard, and serves an authenticated, paginated HTTPS RSS feed for Dossier.

## Quick Start (Windows 11)

```powershell
# From the repository root
.\.venv\Scripts\job-radar.exe status

# Generate Dossier portal config (offset-paginated), local CA/TLS certs, and ACL-restricted bearer token
.\.venv\Scripts\job-radar.exe dossier config

# Validate configured company boards (grouped by provider)
.\.venv\Scripts\job-radar.exe sources validate

# Run a live scan across verified boards
.\.venv\Scripts\job-radar.exe scan

# Launch the local dashboard (http://127.0.0.1:8765) + Dossier HTTPS feed (https://0.0.0.0:8443)
.\.venv\Scripts\job-radar.exe dashboard
```

## CLI Reference

- `job-radar startup` — Boot-time-gated daily scan (`Asia/Kolkata` >= 09:00 AM, bounded network readiness retries, persistent logs in `%LOCALAPPDATA%\JobRadar\logs\startup.log`)
- `job-radar scan [--force]` — Manual scan across all enabled boards
- `job-radar status` — Show storage paths, counts, and last scan status
- `job-radar sources` — List configured company boards (enabled and disabled)
- `job-radar sources validate` — Health-check all enabled public boards with provider summary
- `job-radar import-emails <path>` — Import `.eml` job-alert emails from portals without public APIs
- `job-radar dashboard` — Run local dashboard (`127.0.0.1:8765`) and Dossier HTTPS feed (`8443`)
- `job-radar export --format csv|json|rss|atom` — Export normalized job postings
- `job-radar dossier status|config|test` — Manage and verify Dossier integration & key ACLs
- `job-radar install-startup` / `uninstall-startup` — Manage Windows Task Scheduler `AtLogOn` job

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Sources & Indian Portal Feasibility](docs/SOURCES.md)
- [Windows 11 Setup, Scheduling & ACL Security](docs/WINDOWS_SETUP.md)
- [Database Schema, Reconciliation & Pagination](docs/DATABASE.md)
- [Dossier Integration](docs/DOSSIER_INTEGRATION.md)
