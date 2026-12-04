"""Tests for Windows boot-time detection and IST 09:00 AM daily startup scheduling."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.models.job import AdapterStatus, NormalizedJob
from job_radar.normalizers import normalize_job
from job_radar.scheduler import evaluate_boot_eligibility, run_startup_check

IST = ZoneInfo("Asia/Kolkata")


class _StubAdapter(SourceAdapter):
    adapter_name = "stub"

    def __init__(self, fail: bool = False) -> None:
        super().__init__(source_key="stub:test")
        self.fail = fail
        self.calls = 0

    def normalize_job(self, raw):
        raise NotImplementedError

    async def discover_jobs(self, *, etag=None, last_modified=None) -> DiscoveryResult:
        self.calls += 1
        if self.fail:
            return DiscoveryResult(
                source_key=self.source_key,
                health=self._record_health(status=AdapterStatus.UNAVAILABLE, message="Simulated failure"),
            )
        job = normalize_job(
            NormalizedJob(
                external_id="stub-1",
                source="stub",
                company="Groww",
                title="Backend Engineer",
                location="Bengaluru, India",
                description_text="Python and PostgreSQL",
            )
        )
        return DiscoveryResult(
            source_key=self.source_key,
            jobs=[job],
            health=self._record_health(status=AdapterStatus.HEALTHY, jobs_found=1),
        )


def _ist_ts(year: int, month: int, day: int, hour: int, minute: int) -> float:
    return dt.datetime(year, month, day, hour, minute, 0, tzinfo=IST).timestamp()


def test_boot_time_truth_table() -> None:
    # 07:00 AM IST -> Skip
    ok, code, *_ = evaluate_boot_eligibility(
        _ist_ts(2026, 12, 4, 7, 0),
        dt.datetime(2026, 12, 4, 7, 1, tzinfo=IST).astimezone(dt.UTC),
    )
    assert not ok and code == "skipped_before_9am"

    # Boot 08:45 AM IST, user logs in at 10:30 AM IST -> MUST STILL SKIP (uses boot time, not login time!)
    ok, code, *_ = evaluate_boot_eligibility(
        _ist_ts(2026, 12, 4, 8, 45),
        dt.datetime(2026, 12, 4, 10, 30, tzinfo=IST).astimezone(dt.UTC),
    )
    assert not ok and code == "skipped_before_9am"

    # Boot 09:00 AM IST exact -> Eligible
    ok, code, *_ = evaluate_boot_eligibility(
        _ist_ts(2026, 12, 4, 9, 0),
        dt.datetime(2026, 12, 4, 9, 1, tzinfo=IST).astimezone(dt.UTC),
    )
    assert ok and code == "eligible"

    # Boot 10:30 AM IST -> Eligible
    ok, code, *_ = evaluate_boot_eligibility(
        _ist_ts(2026, 12, 4, 10, 30),
        dt.datetime(2026, 12, 4, 10, 31, tzinfo=IST).astimezone(dt.UTC),
    )
    assert ok and code == "eligible"

    # Windows booted yesterday and remained running into today past 9 AM -> Skip
    ok, code, *_ = evaluate_boot_eligibility(
        _ist_ts(2026, 12, 3, 22, 0),
        dt.datetime(2026, 12, 4, 9, 30, tzinfo=IST).astimezone(dt.UTC),
    )
    assert not ok and code == "skipped_prior_boot_day"


def test_startup_lifecycle_duplicate_events_and_next_day_scanning(tmp_path: Path) -> None:
    db_path = tmp_path / "sched.db"
    lock_path = tmp_path / "sched.lock"
    adapter = _StubAdapter()

    # 1. Boot at 08:45 AM, login at 10:30 AM -> skipped
    d1 = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 4, 8, 45),
        now_fn=lambda: dt.datetime(2026, 12, 4, 10, 30, tzinfo=IST).astimezone(dt.UTC),
        db_path=db_path,
        lock_path=lock_path,
        adapters=[adapter],
    )
    assert d1.action == "skipped_before_9am"
    assert adapter.calls == 0

    # 2. Boot at 10:30 AM -> scans once
    d2 = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 4, 10, 30),
        now_fn=lambda: dt.datetime(2026, 12, 4, 10, 31, tzinfo=IST).astimezone(dt.UTC),
        db_path=db_path,
        lock_path=lock_path,
        adapters=[adapter],
    )
    assert d2.action == "scanned"
    assert adapter.calls == 1

    # 3. Duplicate startup / reboot at 14:00 PM same IST day -> skipped!
    d3 = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 4, 14, 0),
        now_fn=lambda: dt.datetime(2026, 12, 4, 14, 2, tzinfo=IST).astimezone(dt.UTC),
        db_path=db_path,
        lock_path=lock_path,
        adapters=[adapter],
    )
    assert d3.action == "skipped_already_attempted"
    assert adapter.calls == 1

    # 4. Next day at 10:00 AM -> scans again!
    d4 = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 5, 10, 0),
        now_fn=lambda: dt.datetime(2026, 12, 5, 10, 1, tzinfo=IST).astimezone(dt.UTC),
        db_path=db_path,
        lock_path=lock_path,
        adapters=[adapter],
    )
    assert d4.action == "scanned"
    assert adapter.calls == 2


def test_failed_startup_attempt_counts_as_consumed_no_retry_loop(tmp_path: Path) -> None:
    db_path = tmp_path / "fail_sched.db"
    lock_path = tmp_path / "fail_sched.lock"
    failing = _StubAdapter(fail=True)

    d1 = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 4, 20, 0),
        now_fn=lambda: dt.datetime(2026, 12, 4, 20, 1, tzinfo=IST).astimezone(dt.UTC),
        db_path=db_path,
        lock_path=lock_path,
        adapters=[failing],
    )
    assert d1.action == "scanned"
    assert d1.scan_summary is not None
    assert d1.scan_summary.status == "failed"
    assert failing.calls == 1

    # Reboot later same day: must NOT retry endlessly
    d2 = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 4, 21, 0),
        now_fn=lambda: dt.datetime(2026, 12, 4, 21, 1, tzinfo=IST).astimezone(dt.UTC),
        db_path=db_path,
        lock_path=lock_path,
        adapters=[failing],
    )
    assert d2.action == "skipped_already_attempted"
    assert failing.calls == 1
