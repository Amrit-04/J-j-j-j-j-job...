# Database Schema & Lifecycle

Job Radar stores all state in a local SQLite database using WAL mode (`PRAGMA journal_mode=WAL;`), foreign keys (`PRAGMA foreign_keys=ON;`), and explicit versioned migrations in `src/job_radar/database/migrations.py`.

## Storage Location

- Default Windows location: `%LOCALAPPDATA%\JobRadar\job_radar.db`
- Override environment variable: `JOB_RADAR_HOME`

## Tables

| Table | Purpose |
|---|---|
| `schema_migrations` | Tracks applied migration version numbers and timestamps |
| `companies` | Synced copy of `config/companies.json` with unique `(ats_provider, board_identifier)` |
| `sources` | Per-source health, HTTP status, `etag`, `last_modified`, `consecutive_failures`, `jobs_found` |
| `scan_runs` | Execution ledger (`trigger_type`, `ist_date`, `boot_time_utc`, `boot_time_ist`, `status`, `counts_as_daily_attempt`, metrics) |
| `jobs` | Deduplicated canonical job records (`canonical_key` unique, normalized fields, fingerprints, India/seniority flags) |
| `job_source_mappings` | Maps `(source, external_id)` -> `job_id`, preserving original `source_url` and `application_url` across merged duplicates |
| `job_events` | Immutable audit events (`NEW`, `UPDATED`, `POTENTIALLY_EXPIRED`, `EXPIRED`, `SAVED`, `DISMISSED`, `RESTORED`) |
| `profile_scores` | Separate deterministic 0-100 scores, breakdowns, tiers, and reasons per `(job_id, profile_id)` |
| `saved_jobs` | Manually bookmarked postings |
| `dismissed_jobs` | Manually dismissed postings (can be restored anytime) |
| `dossier_requests` | Non-personal telemetry of Dossier RSS feed queries and item counts |

## Deduplication Priority

1. `(source, external_id)` in `job_source_mappings`
2. Normalized `canonical_url` (with tracking query parameters stripped)
3. `(normalized_company, normalized_title)` with location compatibility check
4. Location compatibility guard (prevents merging Bengaluru and Mumbai openings with the same title)
5. `(normalized_company, description_fingerprint)` with location compatibility check

## Safe Expiration Rules

- A failed HTTP request or source timeout **never** marks existing jobs as expired or deletes them.
- Only when a source returns a healthy non-304 response are missing postings from that source incremented (`missing_scan_count`).
- After `potentially_expired_after_missing_scans` (default `2`), status transitions to `POTENTIALLY_EXPIRED`.
- After `expired_after_missing_scans` (default `4`), status transitions to `EXPIRED`.
