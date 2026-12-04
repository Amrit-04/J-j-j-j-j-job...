"""Tests for SQLite persistence, migrations, interrupted scan recovery, and process locking."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_radar.database import (
    JobRepository,
    LockBusyError,
    ProcessLock,
    apply_migrations,
    init_db,
    open_connection,
    recover_interrupted_scans,
)
from job_radar.models.job import JobLifecycleStatus, NormalizedJob
from job_radar.normalizers import normalize_job


def test_database_migrations_are_explicit_and_idempotent(tmp_path: Path) -> None:
    db_file = tmp_path / "migrations.db"
    conn = open_connection(db_file)
    try:
        applied1 = apply_migrations(conn)
        applied2 = apply_migrations(conn)
        assert applied1 == [1]
        assert applied2 == []

        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        expected = {
            "schema_migrations",
            "companies",
            "sources",
            "scan_runs",
            "jobs",
            "job_source_mappings",
            "job_events",
            "profile_scores",
            "saved_jobs",
            "dismissed_jobs",
            "dossier_requests",
        }
        assert expected.issubset(tables)
    finally:
        conn.close()


def test_interrupted_scan_recovery_and_disappearance_safety(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "lifecycle.db")
    conn = open_connection(db_path)
    try:
        repo = JobRepository(conn)
        # Simulate an interrupted run left in 'running' state
        stale_id = repo.create_scan_run(trigger_type="startup", ist_date="2026-12-03", status="running")
        recovered = recover_interrupted_scans(conn)
        assert recovered == 1
        row = conn.execute("SELECT status FROM scan_runs WHERE id = ?", (stale_id,)).fetchone()
        assert row["status"] == "interrupted"

        # Insert job in scan 1
        s1 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        j = normalize_job(
            NormalizedJob(
                external_id="gh-777",
                source="greenhouse",
                company="TestCo",
                title="Python Developer",
                location="Pune, India",
                description_text="Python and SQL.",
                application_url="https://boards.greenhouse.io/testco/jobs/777",
            )
        )
        jid, _ = repo.upsert_job(j, source_key="greenhouse:testco", scan_id=s1)

        # Scan 2 succeeds without gh-777 -> missing_scan_count = 1 (still not expired)
        s2 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        exp = repo.reconcile_missing_jobs_for_source(
            source_key="greenhouse:testco", scan_id=s2, potentially_expired_after=2, expired_after=3
        )
        assert exp == 0
        assert repo.get_job_detail(jid)["status"] == JobLifecycleStatus.NEW.value

        # Scan 3 succeeds without gh-777 -> POTENTIALLY_EXPIRED
        s3 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        repo.reconcile_missing_jobs_for_source(
            source_key="greenhouse:testco", scan_id=s3, potentially_expired_after=2, expired_after=3
        )
        assert repo.get_job_detail(jid)["status"] == JobLifecycleStatus.POTENTIALLY_EXPIRED.value

        # Scan 4 succeeds without gh-777 -> EXPIRED
        s4 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        exp2 = repo.reconcile_missing_jobs_for_source(
            source_key="greenhouse:testco", scan_id=s4, potentially_expired_after=2, expired_after=3
        )
        assert exp2 == 1
        assert repo.get_job_detail(jid)["status"] == JobLifecycleStatus.EXPIRED.value
    finally:
        conn.close()


def test_save_dismiss_restore_workflow(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "actions.db")
    conn = open_connection(db_path)
    try:
        repo = JobRepository(conn)
        j = normalize_job(
            NormalizedJob(
                external_id="j1",
                source="lever",
                company="CRED",
                title="Backend Engineer",
                location="Bengaluru",
            )
        )
        jid, _ = repo.upsert_job(j, source_key="lever:cred", scan_id=None)
        repo.save_job(jid)
        assert len(repo.query_jobs(saved_only=True)) == 1
        repo.dismiss_job(jid)
        assert len(repo.query_jobs(saved_only=True)) == 0
        assert len(repo.query_jobs(include_dismissed=False)) == 0
        assert len(repo.query_jobs(dismissed_only=True)) == 1
        repo.restore_job(jid)
        assert len(repo.query_jobs(include_dismissed=False)) == 1
    finally:
        conn.close()


def test_process_lock_prevents_concurrent_execution(tmp_path: Path) -> None:
    lock_file = tmp_path / "scan.lock"
    lock1 = ProcessLock(lock_file)
    lock2 = ProcessLock(lock_file)
    lock1.acquire()
    try:
        with pytest.raises(LockBusyError):
            lock2.acquire()
    finally:
        lock1.release()

    # Now lock2 must succeed after release
    with lock2:
        assert lock_file.exists()
