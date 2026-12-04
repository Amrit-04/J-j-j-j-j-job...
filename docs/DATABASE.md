# Database Schema, Reconciliation & Pagination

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

## Safe Authoritative Empty-Response Reconciliation

- Reconciliation runs in a second pass after all sources in a scan have been upserted, and **only** for sources whose `DiscoveryResult` has `authoritative=True`, `not_modified=False`, and `health.status == "healthy"`.
- A valid empty list (`[]`) from an authoritative API (e.g., Greenhouse/Lever/Ashby returning zero jobs with HTTP 200 and valid schema) **does** advance the consecutive-missing-scan lifecycle.
- Failed requests, timeouts, malformed JSON/XML, unexpected payload shapes, `304 Not Modified` responses, and partial pagination failures set `authoritative=False` and **never** expire or delete existing jobs.
- Lifecycle transitions:
  1. 1st authoritative absence: job retained (`missing_scan_count = 1`).
  2. 2nd consecutive authoritative absence (`potentially_expired_after_missing_scans = 2`): transitions to `POTENTIALLY_EXPIRED`.
  3. 4th consecutive authoritative absence (`expired_after_missing_scans = 4`): transitions to `EXPIRED`.
  4. Reappearing job: resets `missing_scan_count = 0` and restores `EXISTING` status.

## Deterministic Pagination & Filtering

- `JobRepository.count_jobs()` and `JobRepository.query_jobs()` share the exact `_build_job_filters()` builder so totals and paginated slices never diverge.
- Ordering is deterministic (`sort_score DESC, COALESCE(j.posted_at, j.first_seen_at) DESC, j.id DESC`), guaranteeing stable page boundaries.
- When `remote_only=True`, city filtering is not applied to remote postings and on-site/hybrid roles are excluded, matching Dossier's own `fitsLocally` semantics.
