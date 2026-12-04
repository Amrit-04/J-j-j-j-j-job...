"""SQLite repository for Job Radar persistence, deduplication, lifecycle, and queries."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

from job_radar.config import CompanyEntry
from job_radar.database.connection import transaction
from job_radar.deduplication.dedupe import (
    build_canonical_key,
    locations_compatible,
    normalize_company_name,
    normalize_job_title,
)
from job_radar.models.job import (
    JobLifecycleStatus,
    NormalizedJob,
    SourceHealth,
)


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


class JobRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # ─── Companies & Sources ─────────────────────────────────────────────────

    def sync_companies(self, companies: list[CompanyEntry]) -> None:
        now = _utc_now_iso()
        with transaction(self.conn):
            for c in companies:
                self.conn.execute(
                    """
                    INSERT INTO companies (
                        name, careers_url, ats_provider, board_identifier, country,
                        known_hiring_locations_json, remote_eligibility, terms_url,
                        verification_evidence, date_last_checked, enabled, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(ats_provider, board_identifier) DO UPDATE SET
                        name = excluded.name,
                        careers_url = excluded.careers_url,
                        country = excluded.country,
                        known_hiring_locations_json = excluded.known_hiring_locations_json,
                        remote_eligibility = excluded.remote_eligibility,
                        terms_url = excluded.terms_url,
                        verification_evidence = excluded.verification_evidence,
                        date_last_checked = excluded.date_last_checked,
                        enabled = excluded.enabled,
                        updated_at = excluded.updated_at
                    """,
                    (
                        c.name,
                        c.careers_url,
                        c.ats_provider,
                        c.board_identifier,
                        c.country,
                        json.dumps(c.known_hiring_locations),
                        c.remote_eligibility,
                        c.terms_url,
                        c.verification_evidence,
                        c.date_last_checked,
                        1 if c.enabled else 0,
                        now,
                    ),
                )

    def get_source_cache(self, source_key: str) -> tuple[str | None, str | None]:
        row = self.conn.execute(
            "SELECT etag, last_modified FROM sources WHERE source_key = ?",
            (source_key,),
        ).fetchone()
        if not row:
            return None, None
        return row["etag"], row["last_modified"]

    def upsert_source_health(
        self,
        health: SourceHealth,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> None:
        now = (health.checked_at or dt.datetime.now(dt.UTC)).isoformat()
        succeeded = health.status == "healthy"
        with transaction(self.conn):
            existing = self.conn.execute(
                "SELECT consecutive_failures, etag, last_modified, last_success_at FROM sources WHERE source_key = ?",
                (health.source_key,),
            ).fetchone()
            failures = 0 if succeeded else ((existing["consecutive_failures"] if existing else 0) + 1)
            new_etag = etag if etag is not None else (existing["etag"] if existing else None)
            new_lm = (
                last_modified
                if last_modified is not None
                else (existing["last_modified"] if existing else None)
            )
            last_success = now if succeeded else (existing["last_success_at"] if existing else None)
            self.conn.execute(
                """
                INSERT INTO sources (
                    source_key, adapter, company, board_identifier, status,
                    last_checked_at, last_success_at, last_http_status, last_message,
                    etag, last_modified, consecutive_failures, jobs_found
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_key) DO UPDATE SET
                    adapter = excluded.adapter,
                    company = excluded.company,
                    board_identifier = excluded.board_identifier,
                    status = excluded.status,
                    last_checked_at = excluded.last_checked_at,
                    last_success_at = excluded.last_success_at,
                    last_http_status = excluded.last_http_status,
                    last_message = excluded.last_message,
                    etag = excluded.etag,
                    last_modified = excluded.last_modified,
                    consecutive_failures = excluded.consecutive_failures,
                    jobs_found = excluded.jobs_found
                """,
                (
                    health.source_key,
                    health.adapter,
                    health.company,
                    health.board_identifier,
                    str(health.status),
                    now,
                    last_success,
                    health.http_status,
                    health.message,
                    new_etag,
                    new_lm,
                    failures,
                    health.jobs_found,
                ),
            )

    def list_sources(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM sources ORDER BY company ASC, source_key ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    # ─── Scan Runs & Daily Ledger ────────────────────────────────────────────

    def has_daily_startup_attempt(self, ist_date: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT * FROM scan_runs
            WHERE ist_date = ? AND trigger_type = 'startup' AND counts_as_daily_attempt = 1
            ORDER BY id DESC LIMIT 1
            """,
            (ist_date,),
        ).fetchone()
        return dict(row) if row else None

    def create_scan_run(
        self,
        *,
        trigger_type: str,
        ist_date: str,
        boot_time_utc: str | None = None,
        boot_time_ist: str | None = None,
        counts_as_daily_attempt: bool = False,
        status: str = "running",
    ) -> int:
        now = _utc_now_iso()
        with transaction(self.conn):
            cur = self.conn.execute(
                """
                INSERT INTO scan_runs (
                    trigger_type, ist_date, boot_time_utc, boot_time_ist,
                    started_at, status, counts_as_daily_attempt
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trigger_type,
                    ist_date,
                    boot_time_utc,
                    boot_time_ist,
                    now,
                    status,
                    1 if counts_as_daily_attempt else 0,
                ),
            )
            return int(cur.lastrowid)

    def finish_scan_run(
        self,
        scan_id: int,
        *,
        status: str,
        sources_total: int,
        sources_succeeded: int,
        sources_failed: int,
        jobs_discovered: int,
        jobs_new: int,
        jobs_updated: int,
        jobs_expired: int,
        error_summary: str | None = None,
    ) -> None:
        now = _utc_now_iso()
        with transaction(self.conn):
            self.conn.execute(
                """
                UPDATE scan_runs SET
                    finished_at = ?,
                    status = ?,
                    sources_total = ?,
                    sources_succeeded = ?,
                    sources_failed = ?,
                    jobs_discovered = ?,
                    jobs_new = ?,
                    jobs_updated = ?,
                    jobs_expired = ?,
                    error_summary = ?
                WHERE id = ?
                """,
                (
                    now,
                    status,
                    sources_total,
                    sources_succeeded,
                    sources_failed,
                    jobs_discovered,
                    jobs_new,
                    jobs_updated,
                    jobs_expired,
                    error_summary,
                    scan_id,
                ),
            )

    def get_last_scan(self) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def list_recent_scans(self, limit: int = 15) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM scan_runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ─── Deduplication & Job Upsert ──────────────────────────────────────────

    def _find_matching_job_row(self, job: NormalizedJob) -> sqlite3.Row | None:
        # 1. Exact (source, external_id)
        row = self.conn.execute(
            """
            SELECT j.* FROM jobs j
            JOIN job_source_mappings m ON m.job_id = j.id
            WHERE m.source = ? AND m.external_id = ?
            LIMIT 1
            """,
            (job.source, job.external_id),
        ).fetchone()
        if row:
            return row

        # 2. Canonical URL
        if job.canonical_url:
            row = self.conn.execute(
                "SELECT * FROM jobs WHERE canonical_url = ? LIMIT 1",
                (job.canonical_url,),
            ).fetchone()
            if row:
                return row

        # 3 & 4. Normalized company + title + compatible location
        norm_co = normalize_company_name(job.company)
        norm_title = normalize_job_title(job.title)
        candidates = self.conn.execute(
            "SELECT * FROM jobs WHERE normalized_company = ? AND normalized_title = ?",
            (norm_co, norm_title),
        ).fetchall()
        for cand in candidates:
            if locations_compatible(
                job.city,
                job.country,
                job.location,
                cand["city"],
                cand["country"],
                cand["location"],
            ):
                return cand

        # 5. Cross-source fallback: same company + identical description fingerprint + compatible location
        if job.description_fingerprint:
            fp_candidates = self.conn.execute(
                "SELECT * FROM jobs WHERE normalized_company = ? AND description_fingerprint = ?",
                (norm_co, job.description_fingerprint),
            ).fetchall()
            for cand in fp_candidates:
                if cand["primary_source"] == job.source:
                    continue
                if locations_compatible(
                    job.city,
                    job.country,
                    job.location,
                    cand["city"],
                    cand["country"],
                    cand["location"],
                ):
                    return cand

        return None

    def upsert_job(
        self,
        job: NormalizedJob,
        *,
        source_key: str,
        scan_id: int | None,
        source_response_at: dt.datetime | None = None,
    ) -> tuple[int, str]:
        """Insert or merge a normalized job. Returns (job_id, action: 'NEW'|'UPDATED'|'EXISTING')."""
        now_iso = _utc_now_iso()
        resp_iso = (source_response_at or dt.datetime.now(dt.UTC)).isoformat()
        posted_iso = job.posted_at.isoformat() if job.posted_at else None
        norm_co = normalize_company_name(job.company)
        norm_title = normalize_job_title(job.title)
        skills_json = json.dumps(job.skills)
        categories_json = json.dumps(job.categories)
        raw_meta_json = json.dumps(job.raw_metadata, default=str)

        with transaction(self.conn):
            existing = self._find_matching_job_row(job)
            if existing is None:
                canonical_key = build_canonical_key(job)
                cur = self.conn.execute(
                    """
                    INSERT INTO jobs (
                        canonical_key, company, normalized_company, title, normalized_title,
                        department, description_html, description_text, description_fingerprint,
                        location, city, state, country, is_remote, remote_eligibility,
                        employment_type, experience_min, experience_max,
                        salary_min, salary_max, salary_currency, salary_period,
                        skills_json, categories_json, posted_at,
                        first_seen_at, last_seen_at, last_updated_at, source_response_at,
                        last_scan_id, application_url, canonical_url,
                        primary_source, primary_external_id, status, missing_scan_count,
                        india_eligible, india_eligibility_reason, seniority_flag
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?
                    )
                    """,
                    (
                        canonical_key,
                        job.company,
                        norm_co,
                        job.title,
                        norm_title,
                        job.department,
                        job.description_html,
                        job.description_text,
                        job.description_fingerprint,
                        job.location,
                        job.city,
                        job.state,
                        job.country,
                        1 if job.is_remote is True else (0 if job.is_remote is False else None),
                        str(job.remote_eligibility),
                        job.employment_type,
                        job.experience_min,
                        job.experience_max,
                        job.salary_min,
                        job.salary_max,
                        job.salary_currency,
                        job.salary_period,
                        skills_json,
                        categories_json,
                        posted_iso,
                        now_iso,
                        now_iso,
                        None,
                        resp_iso,
                        scan_id,
                        job.application_url,
                        job.canonical_url,
                        job.source,
                        job.external_id,
                        JobLifecycleStatus.NEW.value,
                        1 if job.india_eligible is True else (0 if job.india_eligible is False else None),
                        job.india_eligibility_reason,
                        job.seniority_flag,
                    ),
                )
                job_id = int(cur.lastrowid)
                action = "NEW"
                self.conn.execute(
                    "INSERT INTO job_events (job_id, event_type, scan_id, details, created_at) VALUES (?, 'NEW', ?, ?, ?)",
                    (job_id, scan_id, f"Discovered via {source_key}", now_iso),
                )
            else:
                job_id = int(existing["id"])
                meaningful_change = (
                    (
                        job.description_fingerprint
                        and existing["description_fingerprint"]
                        and job.description_fingerprint != existing["description_fingerprint"]
                    )
                    or (job.title != existing["title"])
                    or (job.salary_min != existing["salary_min"] and job.salary_min is not None)
                    or (job.salary_max != existing["salary_max"] and job.salary_max is not None)
                )

                if meaningful_change:
                    new_status = JobLifecycleStatus.UPDATED.value
                    action = "UPDATED"
                    last_updated = now_iso
                elif existing["status"] in (
                    JobLifecycleStatus.POTENTIALLY_EXPIRED.value,
                    JobLifecycleStatus.EXPIRED.value,
                ):
                    new_status = JobLifecycleStatus.EXISTING.value
                    action = "EXISTING"
                    last_updated = now_iso
                else:
                    # Transition previously NEW jobs seen again in a later scan to EXISTING
                    if existing["last_scan_id"] != scan_id and existing["status"] == JobLifecycleStatus.NEW.value:
                        new_status = JobLifecycleStatus.EXISTING.value
                    else:
                        new_status = existing["status"]
                    action = "EXISTING"
                    last_updated = existing["last_updated_at"]

                self.conn.execute(
                    """
                    UPDATE jobs SET
                        title = ?,
                        normalized_title = ?,
                        department = COALESCE(?, department),
                        description_html = COALESCE(?, description_html),
                        description_text = COALESCE(?, description_text),
                        description_fingerprint = COALESCE(?, description_fingerprint),
                        location = COALESCE(?, location),
                        city = COALESCE(?, city),
                        state = COALESCE(?, state),
                        country = COALESCE(?, country),
                        is_remote = COALESCE(?, is_remote),
                        remote_eligibility = CASE WHEN ? != 'unknown' THEN ? ELSE remote_eligibility END,
                        employment_type = COALESCE(?, employment_type),
                        experience_min = COALESCE(?, experience_min),
                        experience_max = COALESCE(?, experience_max),
                        salary_min = COALESCE(?, salary_min),
                        salary_max = COALESCE(?, salary_max),
                        salary_currency = COALESCE(?, salary_currency),
                        salary_period = COALESCE(?, salary_period),
                        skills_json = ?,
                        categories_json = ?,
                        posted_at = COALESCE(?, posted_at),
                        last_seen_at = ?,
                        last_updated_at = ?,
                        source_response_at = ?,
                        last_scan_id = ?,
                        application_url = COALESCE(application_url, ?),
                        canonical_url = COALESCE(canonical_url, ?),
                        status = ?,
                        missing_scan_count = 0,
                        india_eligible = COALESCE(?, india_eligible),
                        india_eligibility_reason = COALESCE(?, india_eligibility_reason),
                        seniority_flag = COALESCE(?, seniority_flag)
                    WHERE id = ?
                    """,
                    (
                        job.title,
                        norm_title,
                        job.department,
                        job.description_html,
                        job.description_text,
                        job.description_fingerprint,
                        job.location,
                        job.city,
                        job.state,
                        job.country,
                        1 if job.is_remote is True else (0 if job.is_remote is False else None),
                        str(job.remote_eligibility),
                        str(job.remote_eligibility),
                        job.employment_type,
                        job.experience_min,
                        job.experience_max,
                        job.salary_min,
                        job.salary_max,
                        job.salary_currency,
                        job.salary_period,
                        skills_json,
                        categories_json,
                        posted_iso,
                        now_iso,
                        last_updated,
                        resp_iso,
                        scan_id,
                        job.application_url,
                        job.canonical_url,
                        new_status,
                        1 if job.india_eligible is True else (0 if job.india_eligible is False else None),
                        job.india_eligibility_reason,
                        job.seniority_flag,
                        job_id,
                    ),
                )
                if meaningful_change:
                    self.conn.execute(
                        "INSERT INTO job_events (job_id, event_type, scan_id, details, created_at) VALUES (?, 'UPDATED', ?, ?, ?)",
                        (job_id, scan_id, f"Updated via {source_key}", now_iso),
                    )

            # Upsert source mapping (preserving original source & application URLs across merges)
            self.conn.execute(
                """
                INSERT INTO job_source_mappings (
                    job_id, source, source_key, external_id, source_url,
                    application_url, raw_metadata_json, first_seen_at, last_seen_at,
                    last_scan_id, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(source, external_id) DO UPDATE SET
                    job_id = excluded.job_id,
                    source_key = excluded.source_key,
                    source_url = COALESCE(excluded.source_url, job_source_mappings.source_url),
                    application_url = COALESCE(excluded.application_url, job_source_mappings.application_url),
                    raw_metadata_json = excluded.raw_metadata_json,
                    last_seen_at = excluded.last_seen_at,
                    last_scan_id = excluded.last_scan_id,
                    is_active = 1
                """,
                (
                    job_id,
                    job.source,
                    source_key,
                    job.external_id,
                    job.source_url,
                    job.application_url,
                    raw_meta_json,
                    now_iso,
                    now_iso,
                    scan_id,
                ),
            )

            # Persist profile scores
            for pid, pscore in job.profile_scores.items():
                self.conn.execute(
                    """
                    INSERT INTO profile_scores (
                        job_id, profile_id, profile_name, score, tier,
                        title_score, skills_score, description_score,
                        location_score, experience_score,
                        reasons_json, matched_skills_json, scored_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(job_id, profile_id) DO UPDATE SET
                        profile_name = excluded.profile_name,
                        score = excluded.score,
                        tier = excluded.tier,
                        title_score = excluded.title_score,
                        skills_score = excluded.skills_score,
                        description_score = excluded.description_score,
                        location_score = excluded.location_score,
                        experience_score = excluded.experience_score,
                        reasons_json = excluded.reasons_json,
                        matched_skills_json = excluded.matched_skills_json,
                        scored_at = excluded.scored_at
                    """,
                    (
                        job_id,
                        pid,
                        pscore.profile_name,
                        pscore.total_score,
                        str(pscore.tier),
                        pscore.breakdown.title,
                        pscore.breakdown.skills,
                        pscore.breakdown.description,
                        pscore.breakdown.location_remote,
                        pscore.breakdown.experience,
                        json.dumps(pscore.reasons),
                        json.dumps(pscore.matched_skills),
                        now_iso,
                    ),
                )

        return job_id, action

    def reconcile_missing_jobs_for_source(
        self,
        *,
        source_key: str,
        scan_id: int,
        potentially_expired_after: int = 2,
        expired_after: int = 4,
    ) -> int:
        """Mark missing jobs only for a source that completed cleanly during this scan."""
        now_iso = _utc_now_iso()
        expired_count = 0
        with transaction(self.conn):
            missing_rows = self.conn.execute(
                """
                SELECT DISTINCT j.id, j.status, j.missing_scan_count
                FROM jobs j
                JOIN job_source_mappings m ON m.job_id = j.id
                WHERE m.source_key = ?
                  AND m.is_active = 1
                  AND (j.last_scan_id IS NULL OR j.last_scan_id != ?)
                  AND j.status NOT IN ('EXPIRED', 'CLOSED')
                """,
                (source_key, scan_id),
            ).fetchall()

            for row in missing_rows:
                job_id = int(row["id"])
                new_missing = int(row["missing_scan_count"]) + 1
                if new_missing >= expired_after:
                    new_status = JobLifecycleStatus.EXPIRED.value
                    self.conn.execute(
                        "UPDATE job_source_mappings SET is_active = 0 WHERE job_id = ? AND source_key = ?",
                        (job_id, source_key),
                    )
                    self.conn.execute(
                        "INSERT INTO job_events (job_id, event_type, scan_id, details, created_at) VALUES (?, 'EXPIRED', ?, ?, ?)",
                        (job_id, scan_id, f"Absent from {source_key} for {new_missing} scans", now_iso),
                    )
                    expired_count += 1
                elif new_missing >= potentially_expired_after:
                    new_status = JobLifecycleStatus.POTENTIALLY_EXPIRED.value
                    if row["status"] != new_status:
                        self.conn.execute(
                            "INSERT INTO job_events (job_id, event_type, scan_id, details, created_at) VALUES (?, 'POTENTIALLY_EXPIRED', ?, ?, ?)",
                            (job_id, scan_id, f"Absent from {source_key} for {new_missing} scans", now_iso),
                        )
                else:
                    new_status = row["status"]

                self.conn.execute(
                    "UPDATE jobs SET missing_scan_count = ?, status = ? WHERE id = ?",
                    (new_missing, new_status, job_id),
                )
        return expired_count

    # ─── Save / Dismiss / Restore ────────────────────────────────────────────

    def save_job(self, job_id: int, notes: str | None = None) -> None:
        now = _utc_now_iso()
        with transaction(self.conn):
            self.conn.execute(
                """
                INSERT INTO saved_jobs (job_id, saved_at, notes) VALUES (?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET notes = COALESCE(excluded.notes, saved_jobs.notes)
                """,
                (job_id, now, notes),
            )
            self.conn.execute("DELETE FROM dismissed_jobs WHERE job_id = ?", (job_id,))
            self.conn.execute(
                "INSERT INTO job_events (job_id, event_type, details, created_at) VALUES (?, 'SAVED', ?, ?)",
                (job_id, notes or "Saved from dashboard", now),
            )

    def unsave_job(self, job_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM saved_jobs WHERE job_id = ?", (job_id,))

    def dismiss_job(self, job_id: int, reason: str | None = None) -> None:
        now = _utc_now_iso()
        with transaction(self.conn):
            self.conn.execute(
                """
                INSERT INTO dismissed_jobs (job_id, dismissed_at, reason) VALUES (?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET dismissed_at = excluded.dismissed_at, reason = excluded.reason
                """,
                (job_id, now, reason),
            )
            self.conn.execute("DELETE FROM saved_jobs WHERE job_id = ?", (job_id,))
            self.conn.execute(
                "INSERT INTO job_events (job_id, event_type, details, created_at) VALUES (?, 'DISMISSED', ?, ?)",
                (job_id, reason or "Dismissed by user", now),
            )

    def restore_job(self, job_id: int) -> None:
        now = _utc_now_iso()
        with transaction(self.conn):
            self.conn.execute("DELETE FROM dismissed_jobs WHERE job_id = ?", (job_id,))
            self.conn.execute(
                "INSERT INTO job_events (job_id, event_type, details, created_at) VALUES (?, 'RESTORED', 'Restored by user', ?)",
                (job_id, now),
            )

    # ─── Queries ─────────────────────────────────────────────────────────────

    def _hydrate_jobs(self, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        if not rows:
            return []
        job_ids = [int(r["id"]) for r in rows]
        placeholders = ",".join("?" for _ in job_ids)

        scores_by_job: dict[int, dict[str, dict[str, Any]]] = {jid: {} for jid in job_ids}
        for s in self.conn.execute(
            f"SELECT * FROM profile_scores WHERE job_id IN ({placeholders})", job_ids
        ).fetchall():
            sd = dict(s)
            sd["reasons"] = json.loads(sd.pop("reasons_json") or "[]")
            sd["matched_skills"] = json.loads(sd.pop("matched_skills_json") or "[]")
            scores_by_job[int(s["job_id"])][s["profile_id"]] = sd

        mappings_by_job: dict[int, list[dict[str, Any]]] = {jid: [] for jid in job_ids}
        for m in self.conn.execute(
            f"SELECT job_id, source, source_key, external_id, source_url, application_url, first_seen_at, last_seen_at, is_active FROM job_source_mappings WHERE job_id IN ({placeholders})",
            job_ids,
        ).fetchall():
            mappings_by_job[int(m["job_id"])].append(dict(m))

        saved_ids = {
            int(r["job_id"])
            for r in self.conn.execute(
                f"SELECT job_id FROM saved_jobs WHERE job_id IN ({placeholders})", job_ids
            ).fetchall()
        }
        dismissed_ids = {
            int(r["job_id"])
            for r in self.conn.execute(
                f"SELECT job_id FROM dismissed_jobs WHERE job_id IN ({placeholders})", job_ids
            ).fetchall()
        }

        items: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            jid = int(d["id"])
            d["skills"] = json.loads(d.pop("skills_json") or "[]")
            d["categories"] = json.loads(d.pop("categories_json") or "[]")
            d["is_remote"] = None if d["is_remote"] is None else bool(d["is_remote"])
            d["india_eligible"] = (
                None if d["india_eligible"] is None else bool(d["india_eligible"])
            )
            d["scores"] = scores_by_job[jid]
            d["best_score"] = max(
                (s["score"] for s in scores_by_job[jid].values()), default=0.0
            )
            d["sources"] = mappings_by_job[jid]
            d["is_saved"] = jid in saved_ids
            d["is_dismissed"] = jid in dismissed_ids
            items.append(d)
        return items

    def _build_job_filters(
        self,
        *,
        category: str | None = None,
        city: str | None = None,
        remote_only: bool = False,
        remote_eligibility: str | None = None,
        india_only: bool = False,
        experience_max: float | None = None,
        posted_within_days: int | None = None,
        min_score: float | None = None,
        company: str | None = None,
        source: str | None = None,
        status: str | None = None,
        exclude_expired: bool = True,
        search_text: str | None = None,
        saved_only: bool = False,
        dismissed_only: bool = False,
        include_dismissed: bool = False,
    ) -> tuple[list[str], list[Any]]:
        where: list[str] = ["1=1"]
        params: list[Any] = []

        if saved_only:
            where.append("EXISTS (SELECT 1 FROM saved_jobs sj WHERE sj.job_id = j.id)")
        elif dismissed_only:
            where.append("EXISTS (SELECT 1 FROM dismissed_jobs dj WHERE dj.job_id = j.id)")
        elif not include_dismissed:
            where.append("NOT EXISTS (SELECT 1 FROM dismissed_jobs dj WHERE dj.job_id = j.id)")

        if exclude_expired and not status:
            where.append("j.status NOT IN ('EXPIRED', 'CLOSED')")
        if status:
            where.append("j.status = ?")
            params.append(status)

        if category:
            where.append("j.categories_json LIKE ?")
            params.append(f'%"{category}"%')

        if remote_only:
            # Exclude on-site and hybrid postings when remote_only is requested.
            where.append(
                "(j.remote_eligibility IN ('remote_india', 'remote_worldwide', 'remote_region') "
                "OR (j.is_remote = 1 AND j.remote_eligibility NOT IN ('on_site', 'hybrid')))"
            )

        # Consistent with Dossier's fitsLocally semantics: do not apply a city filter
        # to remote listings when remote_only is enabled.
        if city and not remote_only:
            where.append("(LOWER(COALESCE(j.city, '')) LIKE ? OR LOWER(COALESCE(j.location, '')) LIKE ?)")
            term = f"%{city.strip().lower()}%"
            params.extend([term, term])

        if remote_eligibility:
            where.append("j.remote_eligibility = ?")
            params.append(remote_eligibility)

        if india_only:
            where.append("j.india_eligible = 1")

        if experience_max is not None:
            where.append("(j.experience_min IS NULL OR j.experience_min <= ?)")
            params.append(experience_max)

        if posted_within_days is not None and posted_within_days > 0:
            cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=posted_within_days)).isoformat()
            where.append("COALESCE(j.posted_at, j.first_seen_at) >= ?")
            params.append(cutoff)

        if company:
            where.append("LOWER(j.company) LIKE ?")
            params.append(f"%{company.strip().lower()}%")

        if source:
            where.append(
                "(LOWER(j.primary_source) = ? OR EXISTS (SELECT 1 FROM job_source_mappings m WHERE m.job_id = j.id AND LOWER(m.source) = ?))"
            )
            sl = source.strip().lower()
            params.extend([sl, sl])

        if min_score is not None:
            if category:
                where.append(
                    "EXISTS (SELECT 1 FROM profile_scores ps WHERE ps.job_id = j.id AND ps.profile_id = ? AND ps.score >= ?)"
                )
                params.extend([category, min_score])
            else:
                where.append(
                    "EXISTS (SELECT 1 FROM profile_scores ps WHERE ps.job_id = j.id AND ps.score >= ?)"
                )
                params.append(min_score)

        if search_text and search_text.strip():
            words = [w.strip().lower() for w in search_text.strip().split() if w.strip()]
            for word in words[:8]:
                like = f"%{word}%"
                where.append(
                    "(LOWER(j.title) LIKE ? OR LOWER(j.company) LIKE ? OR LOWER(COALESCE(j.location, '')) LIKE ? OR LOWER(j.skills_json) LIKE ? OR LOWER(COALESCE(j.description_text, '')) LIKE ?)"
                )
                params.extend([like, like, like, like, like])

        return where, params

    def count_jobs(
        self,
        *,
        category: str | None = None,
        city: str | None = None,
        remote_only: bool = False,
        remote_eligibility: str | None = None,
        india_only: bool = False,
        experience_max: float | None = None,
        posted_within_days: int | None = None,
        min_score: float | None = None,
        company: str | None = None,
        source: str | None = None,
        status: str | None = None,
        exclude_expired: bool = True,
        search_text: str | None = None,
        saved_only: bool = False,
        dismissed_only: bool = False,
        include_dismissed: bool = False,
    ) -> int:
        where, params = self._build_job_filters(
            category=category,
            city=city,
            remote_only=remote_only,
            remote_eligibility=remote_eligibility,
            india_only=india_only,
            experience_max=experience_max,
            posted_within_days=posted_within_days,
            min_score=min_score,
            company=company,
            source=source,
            status=status,
            exclude_expired=exclude_expired,
            search_text=search_text,
            saved_only=saved_only,
            dismissed_only=dismissed_only,
            include_dismissed=include_dismissed,
        )
        sql = f"SELECT COUNT(*) FROM jobs j WHERE {' AND '.join(where)}"
        return int(self.conn.execute(sql, params).fetchone()[0])

    def query_jobs(
        self,
        *,
        category: str | None = None,
        city: str | None = None,
        remote_only: bool = False,
        remote_eligibility: str | None = None,
        india_only: bool = False,
        experience_max: float | None = None,
        posted_within_days: int | None = None,
        min_score: float | None = None,
        company: str | None = None,
        source: str | None = None,
        status: str | None = None,
        exclude_expired: bool = True,
        search_text: str | None = None,
        saved_only: bool = False,
        dismissed_only: bool = False,
        include_dismissed: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        where, params = self._build_job_filters(
            category=category,
            city=city,
            remote_only=remote_only,
            remote_eligibility=remote_eligibility,
            india_only=india_only,
            experience_max=experience_max,
            posted_within_days=posted_within_days,
            min_score=min_score,
            company=company,
            source=source,
            status=status,
            exclude_expired=exclude_expired,
            search_text=search_text,
            saved_only=saved_only,
            dismissed_only=dismissed_only,
            include_dismissed=include_dismissed,
        )

        order_expr = (
            "COALESCE((SELECT ps.score FROM profile_scores ps WHERE ps.job_id = j.id AND ps.profile_id = ?), 0)"
            if category
            else "COALESCE((SELECT MAX(ps.score) FROM profile_scores ps WHERE ps.job_id = j.id), 0)"
        )
        order_params: list[Any] = [category] if category else []

        sql = f"""
            SELECT j.*, {order_expr} AS sort_score
            FROM jobs j
            WHERE {' AND '.join(where)}
            ORDER BY sort_score DESC, COALESCE(j.posted_at, j.first_seen_at) DESC, j.id DESC
            LIMIT ? OFFSET ?
        """
        rows = self.conn.execute(sql, [*order_params, *params, limit, offset]).fetchall()
        return self._hydrate_jobs(rows)

    def get_job_detail(self, job_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return None
        item = self._hydrate_jobs([row])[0]
        events = self.conn.execute(
            "SELECT * FROM job_events WHERE job_id = ? ORDER BY id DESC LIMIT 30",
            (job_id,),
        ).fetchall()
        item["events"] = [dict(e) for e in events]
        return item

    def get_overview_stats(self) -> dict[str, Any]:
        now = dt.datetime.now(dt.UTC)
        today_cutoff = (now - dt.timedelta(days=1)).isoformat()
        week_cutoff = (now - dt.timedelta(days=7)).isoformat()

        total = self.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status NOT IN ('EXPIRED', 'CLOSED')"
        ).fetchone()[0]
        new_today = self.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE first_seen_at >= ? AND status NOT IN ('EXPIRED', 'CLOSED')",
            (today_cutoff,),
        ).fetchone()[0]
        new_week = self.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE first_seen_at >= ? AND status NOT IN ('EXPIRED', 'CLOSED')",
            (week_cutoff,),
        ).fetchone()[0]
        saved_count = self.conn.execute("SELECT COUNT(*) FROM saved_jobs").fetchone()[0]

        by_category: dict[str, int] = {}
        for pid in ("sde", "aiml", "datascience"):
            cnt = self.conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE categories_json LIKE ? AND status NOT IN ('EXPIRED', 'CLOSED')",
                (f'%"{pid}"%',),
            ).fetchone()[0]
            by_category[pid] = cnt

        by_city = [
            {"city": r["city_label"], "count": r["cnt"]}
            for r in self.conn.execute(
                """
                SELECT COALESCE(city, CASE WHEN is_remote = 1 THEN 'Remote' ELSE 'Unspecified' END) AS city_label,
                       COUNT(*) AS cnt
                FROM jobs
                WHERE status NOT IN ('EXPIRED', 'CLOSED')
                GROUP BY city_label
                ORDER BY cnt DESC
                LIMIT 15
                """
            ).fetchall()
        ]

        by_company = [
            {"company": r["company"], "count": r["cnt"]}
            for r in self.conn.execute(
                """
                SELECT company, COUNT(*) AS cnt
                FROM jobs
                WHERE status NOT IN ('EXPIRED', 'CLOSED')
                GROUP BY company
                ORDER BY cnt DESC
                LIMIT 15
                """
            ).fetchall()
        ]

        by_source = [
            {"source": r["source"], "count": r["cnt"]}
            for r in self.conn.execute(
                """
                SELECT source, COUNT(DISTINCT job_id) AS cnt
                FROM job_source_mappings
                WHERE is_active = 1
                GROUP BY source
                ORDER BY cnt DESC
                """
            ).fetchall()
        ]

        last_scan = self.get_last_scan()
        failing_sources = [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM sources WHERE status != 'healthy' ORDER BY last_checked_at DESC LIMIT 20"
            ).fetchall()
        ]

        return {
            "total_jobs": total,
            "new_today": new_today,
            "new_week": new_week,
            "saved_count": saved_count,
            "by_category": by_category,
            "by_city": by_city,
            "by_company": by_company,
            "by_source": by_source,
            "last_scan": last_scan,
            "failing_sources": failing_sources,
        }

    # ─── Dossier Request Telemetry (no personal data) ────────────────────────

    def log_dossier_request(
        self, *, query_summary: str, jobs_returned: int, status_code: int = 200
    ) -> None:
        now = _utc_now_iso()
        with transaction(self.conn):
            self.conn.execute(
                "INSERT INTO dossier_requests (requested_at, query_summary, jobs_returned, status_code) VALUES (?, ?, ?, ?)",
                (now, query_summary[:250], jobs_returned, status_code),
            )

    def get_dossier_stats(self) -> dict[str, Any]:
        last_ok = self.conn.execute(
            "SELECT * FROM dossier_requests WHERE status_code = 200 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        total_served = self.conn.execute(
            "SELECT COALESCE(SUM(jobs_returned), 0) FROM dossier_requests WHERE status_code = 200"
        ).fetchone()[0]
        total_reqs = self.conn.execute(
            "SELECT COUNT(*) FROM dossier_requests"
        ).fetchone()[0]
        return {
            "last_successful_request": dict(last_ok) if last_ok else None,
            "total_jobs_served": int(total_served),
            "total_requests": int(total_reqs),
        }
