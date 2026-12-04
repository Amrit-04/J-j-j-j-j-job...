"""Explicit, versioned SQLite database migrations."""

from __future__ import annotations

import datetime as dt
import sqlite3

MIGRATIONS: list[tuple[int, str, str]] = [
    (
        1,
        "Initial schema: companies, sources, jobs, mappings, scan_runs, events, scores, saved/dismissed, dossier_requests",
        """
        CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            careers_url TEXT NOT NULL,
            ats_provider TEXT NOT NULL,
            board_identifier TEXT NOT NULL,
            country TEXT NOT NULL DEFAULT 'IN',
            known_hiring_locations_json TEXT NOT NULL DEFAULT '[]',
            remote_eligibility TEXT NOT NULL DEFAULT 'unknown',
            terms_url TEXT,
            verification_evidence TEXT NOT NULL,
            date_last_checked TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL,
            UNIQUE(ats_provider, board_identifier)
        );

        CREATE TABLE IF NOT EXISTS sources (
            source_key TEXT PRIMARY KEY,
            adapter TEXT NOT NULL,
            company TEXT,
            board_identifier TEXT,
            status TEXT NOT NULL DEFAULT 'healthy',
            last_checked_at TEXT,
            last_success_at TEXT,
            last_http_status INTEGER,
            last_message TEXT,
            etag TEXT,
            last_modified TEXT,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            jobs_found INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS scan_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trigger_type TEXT NOT NULL,
            ist_date TEXT NOT NULL,
            boot_time_utc TEXT,
            boot_time_ist TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            counts_as_daily_attempt INTEGER NOT NULL DEFAULT 0,
            sources_total INTEGER NOT NULL DEFAULT 0,
            sources_succeeded INTEGER NOT NULL DEFAULT 0,
            sources_failed INTEGER NOT NULL DEFAULT 0,
            jobs_discovered INTEGER NOT NULL DEFAULT 0,
            jobs_new INTEGER NOT NULL DEFAULT 0,
            jobs_updated INTEGER NOT NULL DEFAULT 0,
            jobs_expired INTEGER NOT NULL DEFAULT 0,
            error_summary TEXT
        );

        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_key TEXT NOT NULL UNIQUE,
            company TEXT NOT NULL,
            normalized_company TEXT NOT NULL,
            title TEXT NOT NULL,
            normalized_title TEXT NOT NULL,
            department TEXT,
            description_html TEXT,
            description_text TEXT,
            description_fingerprint TEXT,
            location TEXT,
            city TEXT,
            state TEXT,
            country TEXT,
            is_remote INTEGER,
            remote_eligibility TEXT NOT NULL DEFAULT 'unknown',
            employment_type TEXT,
            experience_min REAL,
            experience_max REAL,
            salary_min REAL,
            salary_max REAL,
            salary_currency TEXT,
            salary_period TEXT,
            skills_json TEXT NOT NULL DEFAULT '[]',
            categories_json TEXT NOT NULL DEFAULT '[]',
            posted_at TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            last_updated_at TEXT,
            source_response_at TEXT,
            last_scan_id INTEGER REFERENCES scan_runs(id) ON DELETE SET NULL,
            application_url TEXT,
            canonical_url TEXT,
            primary_source TEXT NOT NULL,
            primary_external_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'NEW',
            missing_scan_count INTEGER NOT NULL DEFAULT 0,
            india_eligible INTEGER,
            india_eligibility_reason TEXT,
            seniority_flag TEXT
        );

        CREATE TABLE IF NOT EXISTS job_source_mappings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            source TEXT NOT NULL,
            source_key TEXT NOT NULL,
            external_id TEXT NOT NULL,
            source_url TEXT,
            application_url TEXT,
            raw_metadata_json TEXT NOT NULL DEFAULT '{}',
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            last_scan_id INTEGER REFERENCES scan_runs(id) ON DELETE SET NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            UNIQUE(source, external_id)
        );

        CREATE TABLE IF NOT EXISTS job_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            scan_id INTEGER REFERENCES scan_runs(id) ON DELETE SET NULL,
            details TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS profile_scores (
            job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            profile_id TEXT NOT NULL,
            profile_name TEXT NOT NULL,
            score REAL NOT NULL,
            tier TEXT NOT NULL,
            title_score REAL NOT NULL DEFAULT 0,
            skills_score REAL NOT NULL DEFAULT 0,
            description_score REAL NOT NULL DEFAULT 0,
            location_score REAL NOT NULL DEFAULT 0,
            experience_score REAL NOT NULL DEFAULT 0,
            reasons_json TEXT NOT NULL DEFAULT '[]',
            matched_skills_json TEXT NOT NULL DEFAULT '[]',
            scored_at TEXT NOT NULL,
            PRIMARY KEY (job_id, profile_id)
        );

        CREATE TABLE IF NOT EXISTS saved_jobs (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
            saved_at TEXT NOT NULL,
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS dismissed_jobs (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
            dismissed_at TEXT NOT NULL,
            reason TEXT
        );

        CREATE TABLE IF NOT EXISTS dossier_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            requested_at TEXT NOT NULL,
            query_summary TEXT NOT NULL,
            jobs_returned INTEGER NOT NULL DEFAULT 0,
            status_code INTEGER NOT NULL DEFAULT 200
        );

        CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
        CREATE INDEX IF NOT EXISTS idx_jobs_india ON jobs(india_eligible);
        CREATE INDEX IF NOT EXISTS idx_jobs_canonical_url ON jobs(canonical_url);
        CREATE INDEX IF NOT EXISTS idx_jobs_company_title ON jobs(normalized_company, normalized_title);
        CREATE INDEX IF NOT EXISTS idx_jobs_desc_fp ON jobs(description_fingerprint);
        CREATE INDEX IF NOT EXISTS idx_jobs_last_seen ON jobs(last_seen_at);
        CREATE INDEX IF NOT EXISTS idx_jobs_posted_at ON jobs(posted_at);
        CREATE INDEX IF NOT EXISTS idx_mappings_job_id ON job_source_mappings(job_id);
        CREATE INDEX IF NOT EXISTS idx_mappings_source_key ON job_source_mappings(source_key);
        CREATE INDEX IF NOT EXISTS idx_scan_runs_ist_date ON scan_runs(ist_date, trigger_type);
        CREATE INDEX IF NOT EXISTS idx_scores_profile_score ON profile_scores(profile_id, score DESC);
        CREATE INDEX IF NOT EXISTS idx_events_job_id ON job_events(job_id);
        """,
    ),
]


def apply_migrations(conn: sqlite3.Connection) -> list[int]:
    """Apply any pending SQLite migrations inside transactions and return applied version IDs."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            applied_at TEXT NOT NULL
        );
        """
    )
    conn.commit()

    applied = {
        row[0]
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }

    newly_applied: list[int] = []
    for version, description, sql in MIGRATIONS:
        if version in applied:
            continue
        with conn:
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (version, description, dt.datetime.now(dt.UTC).isoformat()),
            )
        newly_applied.append(version)
    return newly_applied
