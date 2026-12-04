"""Startup-triggered daily scheduling using actual Windows boot time in Asia/Kolkata."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

import psutil

from job_radar.adapters.base import SourceAdapter
from job_radar.collectors.pipeline import ScanSummary, execute_scan
from job_radar.config import CompaniesRegistry, ProfilesConfig, Settings, load_settings
from job_radar.database import JobRepository, LockBusyError, ProcessLock, init_db, open_connection

IST = ZoneInfo("Asia/Kolkata")


@dataclass
class StartupDecision:
    action: str  # "scanned" | "skipped_before_9am" | "skipped_prior_boot_day" | "skipped_already_attempted" | "skipped_lock_busy"
    reason: str
    boot_time_utc: dt.datetime
    boot_time_ist: dt.datetime
    now_ist: dt.datetime
    ist_date: str
    scan_summary: ScanSummary | None = None


def get_system_boot_timestamp() -> float:
    """Return actual OS boot time as a UTC epoch timestamp via psutil.boot_time()."""
    return float(psutil.boot_time())


def evaluate_boot_eligibility(
    boot_timestamp: float,
    now_utc: dt.datetime | None = None,
    *,
    min_hour: int = 9,
    min_minute: int = 0,
    tz_name: str = "Asia/Kolkata",
) -> tuple[bool, str, str, dt.datetime, dt.datetime, dt.datetime]:
    """Evaluate whether the current boot qualifies for today's scheduled scan."""
    tz = ZoneInfo(tz_name)
    now = now_utc or dt.datetime.now(dt.UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.UTC)

    boot_utc = dt.datetime.fromtimestamp(boot_timestamp, tz=dt.UTC)
    boot_ist = boot_utc.astimezone(tz)
    now_ist = now.astimezone(tz)
    ist_date = now_ist.date().isoformat()

    if boot_ist.date() != now_ist.date():
        return (
            False,
            "skipped_prior_boot_day",
            (
                f"System booted on {boot_ist.date().isoformat()} at {boot_ist.strftime('%H:%M:%S')} IST, "
                f"before today ({ist_date}); skipping scheduled scan."
            ),
            boot_utc,
            boot_ist,
            now_ist,
        )

    cutoff = boot_ist.replace(hour=min_hour, minute=min_minute, second=0, microsecond=0)
    if boot_ist < cutoff:
        return (
            False,
            "skipped_before_9am",
            (
                f"System booted at {boot_ist.strftime('%H:%M:%S')} IST, "
                f"which is before {min_hour:02d}:{min_minute:02d} IST; skipping scheduled scan."
            ),
            boot_utc,
            boot_ist,
            now_ist,
        )

    return (
        True,
        "eligible",
        f"System booted at {boot_ist.strftime('%H:%M:%S')} IST (>= {min_hour:02d}:{min_minute:02d} IST).",
        boot_utc,
        boot_ist,
        now_ist,
    )


def run_startup_check(
    *,
    boot_time_fn: Callable[[], float] = get_system_boot_timestamp,
    now_fn: Callable[[], dt.datetime] | None = None,
    db_path: Path | None = None,
    lock_path: Path | None = None,
    settings: Settings | None = None,
    profiles: ProfilesConfig | None = None,
    companies: CompaniesRegistry | None = None,
    adapters: list[SourceAdapter] | None = None,
) -> StartupDecision:
    """Execute `job-radar startup`: boot-time check -> lock -> daily ledger -> bounded scan."""
    cfg = settings or load_settings()
    now_utc = now_fn() if now_fn else dt.datetime.now(dt.UTC)
    boot_ts = boot_time_fn()

    eligible, status_code, reason, boot_utc, boot_ist, now_ist = evaluate_boot_eligibility(
        boot_ts,
        now_utc,
        min_hour=cfg.app.startup_min_hour,
        min_minute=cfg.app.startup_min_minute,
        tz_name=cfg.app.timezone,
    )
    ist_date = now_ist.date().isoformat()

    if not eligible:
        return StartupDecision(
            action=status_code,
            reason=reason,
            boot_time_utc=boot_utc,
            boot_time_ist=boot_ist,
            now_ist=now_ist,
            ist_date=ist_date,
        )

    try:
        lock = ProcessLock(lock_path)
        lock.acquire()
    except LockBusyError as exc:
        return StartupDecision(
            action="skipped_lock_busy",
            reason=str(exc),
            boot_time_utc=boot_utc,
            boot_time_ist=boot_ist,
            now_ist=now_ist,
            ist_date=ist_date,
        )

    try:
        resolved_db = init_db(db_path)
        conn = open_connection(resolved_db)
        try:
            repo = JobRepository(conn)
            existing_attempt = repo.has_daily_startup_attempt(ist_date)
            if existing_attempt:
                return StartupDecision(
                    action="skipped_already_attempted",
                    reason=(
                        f"Daily startup scan already attempted for {ist_date} "
                        f"(scan #{existing_attempt['id']}, status={existing_attempt['status']})."
                    ),
                    boot_time_utc=boot_utc,
                    boot_time_ist=boot_ist,
                    now_ist=now_ist,
                    ist_date=ist_date,
                )

            # Persist the daily attempt immediately so transient failures cannot trigger reboot retry loops
            scan_id = repo.create_scan_run(
                trigger_type="startup",
                ist_date=ist_date,
                boot_time_utc=boot_utc.isoformat(),
                boot_time_ist=boot_ist.isoformat(),
                counts_as_daily_attempt=True,
                status="running",
            )
            summary = asyncio.run(
                execute_scan(
                    scan_id=scan_id,
                    repo=repo,
                    settings=cfg,
                    profiles=profiles,
                    companies=companies,
                    adapters=adapters,
                )
            )
            return StartupDecision(
                action="scanned",
                reason=f"Completed daily startup scan #{scan_id} ({summary.status}).",
                boot_time_utc=boot_utc,
                boot_time_ist=boot_ist,
                now_ist=now_ist,
                ist_date=ist_date,
                scan_summary=summary,
            )
        finally:
            conn.close()
    finally:
        lock.release()
