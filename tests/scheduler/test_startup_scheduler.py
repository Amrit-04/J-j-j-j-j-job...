"""Tests for Windows boot-time detection, IST 09:00 scheduling, network readiness, and logging."""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from typer.testing import CliRunner

from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.cli import app as cli_app
from job_radar.config import AppConfig, Settings, get_project_root
from job_radar.database import JobRepository, open_connection
from job_radar.logging_utils import configure_logging
from job_radar.models.job import AdapterStatus, NormalizedJob
from job_radar.normalizers import normalize_job
from job_radar.scheduler import (
    evaluate_boot_eligibility,
    run_startup_check,
    wait_for_network_readiness,
)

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
                authoritative=False,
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
            authoritative=True,
        )


def _ist_ts(year: int, month: int, day: int, hour: int, minute: int) -> float:
    return dt.datetime(year, month, day, hour, minute, 0, tzinfo=IST).timestamp()


def _always_online(host: str, port: int, timeout: float) -> bool:
    return True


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
        network_probe_fn=_always_online,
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
        network_probe_fn=_always_online,
        db_path=db_path,
        lock_path=lock_path,
        adapters=[adapter],
    )
    assert d2.action == "scanned"
    assert adapter.calls == 1

    # 3. Repeated logon / reboot at 14:00 PM same IST day -> skipped!
    d3 = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 4, 14, 0),
        now_fn=lambda: dt.datetime(2026, 12, 4, 14, 2, tzinfo=IST).astimezone(dt.UTC),
        network_probe_fn=_always_online,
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
        network_probe_fn=_always_online,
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
        network_probe_fn=_always_online,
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
        network_probe_fn=_always_online,
        db_path=db_path,
        lock_path=lock_path,
        adapters=[failing],
    )
    assert d2.action == "skipped_already_attempted"
    assert failing.calls == 1


def test_network_readiness_retries_and_bounded_failure(tmp_path: Path) -> None:
    sleeps: list[float] = []
    calls = 0

    def flaky_probe(host: str, port: int, timeout: float) -> bool:
        nonlocal calls
        calls += 1
        return calls >= 3

    ready, attempts = wait_for_network_readiness(
        probe_fn=flaky_probe,
        retries=3,
        delay_seconds=2.5,
        timeout_seconds=1.0,
        sleep_fn=sleeps.append,
    )
    assert ready is True
    assert attempts == 3
    assert sleeps == [2.5, 2.5]

    # Network stays unavailable after all bounded retries -> consumes daily attempt, logs, no loop
    db_path = tmp_path / "net_fail.db"
    lock_path = tmp_path / "net_fail.lock"
    cfg = Settings(
        app=AppConfig(
            network_check_retries=2,
            network_check_delay_seconds=0.01,
            network_check_timeout_seconds=0.5,
        )
    )
    adapter = _StubAdapter()
    offline_sleeps: list[float] = []

    d_offline = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 4, 10, 0),
        now_fn=lambda: dt.datetime(2026, 12, 4, 10, 1, tzinfo=IST).astimezone(dt.UTC),
        network_probe_fn=lambda h, p, t: False,
        sleep_fn=offline_sleeps.append,
        db_path=db_path,
        lock_path=lock_path,
        settings=cfg,
        adapters=[adapter],
    )
    assert d_offline.action == "network_unavailable"
    assert d_offline.network_attempts == 3
    assert adapter.calls == 0

    conn = open_connection(db_path)
    try:
        last_scan = JobRepository(conn).get_last_scan()
        assert last_scan is not None
        assert last_scan["status"] == "network_unavailable"
        assert last_scan["counts_as_daily_attempt"] == 1
    finally:
        conn.close()

    # Subsequent logon/reboot on same day respects daily attempt rule
    d_repeat = run_startup_check(
        boot_time_fn=lambda: _ist_ts(2026, 12, 4, 11, 0),
        now_fn=lambda: dt.datetime(2026, 12, 4, 11, 1, tzinfo=IST).astimezone(dt.UTC),
        network_probe_fn=_always_online,
        db_path=db_path,
        lock_path=lock_path,
        settings=cfg,
        adapters=[adapter],
    )
    assert d_repeat.action == "skipped_already_attempted"


def test_startup_logging_and_task_scheduler_config(tmp_path: Path, monkeypatch) -> None:
    # Reset root job_radar logger handlers to verify file logging into isolated JOB_RADAR_HOME
    root_logger = logging.getLogger("job_radar")
    for h in list(root_logger.handlers):
        root_logger.removeHandler(h)
        h.close()

    configure_logging(log_filename="startup.log")
    monkeypatch.setattr(
        "job_radar.cli.run_startup_check",
        lambda: (_ for _ in ()).throw(RuntimeError("boom in headless mode")),
    )
    runner = CliRunner()
    res = runner.invoke(cli_app, ["startup"])
    assert res.exit_code == 1

    log_file = tmp_path / "job_radar_home" / "logs" / "startup.log"
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "boom in headless mode" in content

    # Verify Task Scheduler script and XML use user-level AtLogOn without RunOnlyIfNetworkAvailable
    root = get_project_root()
    ps1 = (root / "scripts" / "install_startup.ps1").read_text(encoding="utf-8")
    xml_text = (root / "task-scheduler" / "job-radar-task.xml").read_text(encoding="utf-8")
    assert "-AtLogOn" in ps1
    assert "-RunOnlyIfNetworkAvailable" not in ps1
    assert "AtStartup" not in ps1
    assert "<LogonTrigger>" in xml_text
    assert "<BootTrigger>" not in xml_text
    assert "<RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>" in xml_text
    assert "<RunLevel>LeastPrivilege</RunLevel>" in xml_text
