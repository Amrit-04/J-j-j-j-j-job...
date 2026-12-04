# Job Radar Architecture

Job Radar is a native Windows 11 Python 3.12 application for discovering, normalizing, deduplicating, scoring, and exporting Indian technology job opportunities, with native RSS portal integration for [Dossier](https://github.com/AienTech/dossier).

## System Overview

```text
+-----------------------------------------------------------------------+
| Windows Task Scheduler (Boot + Logon -> job-radar startup)            |
|  - Checks psutil.boot_time() in Asia/Kolkata (>= 09:00 AM IST)        |
|  - Acquires exclusive ProcessLock (%LOCALAPPDATA%\JobRadar\locks)     |
|  - Checks daily ledger in SQLite (1 scheduled attempt per IST date)   |
+----------------------------------+------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+
| Collection Pipeline (src/job_radar/collectors/pipeline.py)            |
|  - SafeHttpClient: HTTPS only, timeouts, bounded concurrency,         |
|    domain pacing, ETag / Last-Modified caching, size caps             |
|  - Modular Adapters: Greenhouse, Lever (Global/EU), Ashby, JSON-LD,   |
|    RSS/Atom, Email Alerts (.eml)                                      |
+----------------------------------+------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+
| Normalization, Filtering, Deduplication & Scoring                     |
|  - HTML sanitization (bleach) + SHA-256 description fingerprint       |
|  - India location & remote eligibility classification                 |
|  - 5-tier cross-source deduplication (no false merges)                |
|  - Deterministic 100-pt relevance engine (SDE, AI/ML, Data Science)   |
+----------------------------------+------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+
| SQLite Storage (%LOCALAPPDATA%\JobRadar\job_radar.db, WAL mode)       |
|  - Versioned migrations, job_source_mappings, scan_runs, job_events,  |
|    profile_scores, saved_jobs, dismissed_jobs, dossier_requests       |
+-------------------+---------------------------------+-----------------+
                    |                                 |
                    v                                 v
+------------------------------------+  +-------------------------------+
| Local Dashboard (127.0.0.1:8765)   |  | Dossier HTTPS Feed (0.0.0.0:  |
|  - Overview, Jobs, Filters, Detail |  | 8443/dossier/feed.xml)        |
|  - Saved/Dismissed, Exports, Setup |  |  - Local CA + SAN cert        |
+------------------------------------+  |  - Bearer token auth          |
                                        |  - Query-aware RSS 2.0        |
                                        +-------------------------------+
```

## Design Principles

- **Windows 11 Native**: Runs directly on Python 3.12 with `tzdata`, `psutil`, and Windows Task Scheduler; no Docker, Linux, GPU, or paid APIs required.
- **No Background Daemon**: Scheduled collection executes on-demand at qualifying system startup/logon and exits cleanly.
- **Dossier Independence**: Job Radar stores all data locally in SQLite and operates fully when Dossier is offline.
- **Security First**: Untrusted job HTML is bleached before storage/rendering; remote fetches validate HTTPS and public IPs; the dashboard stays bound to `127.0.0.1`; only the authenticated `/dossier/feed.xml` endpoint is exposed on the LAN/Docker HTTPS port.
