"""Startup-triggered daily scheduling using actual Windows boot time in Asia/Kolkata."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import socket
import time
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
logger = logging.getLogger("job_radar.scheduler")

NetworkProbe = Callable[[str, int, float], bool]


@dataclass
class StartupDecision:
    action: str  # "scanned" | "skipped_before_9am" | "skipped_prior_boot_day" | "skipped_already_attempted" | "skipped_lock_busy" | "network_unavailable" | "failed"
    reason: str
    boot_time_utc: dt.datetime
    boot_time_ist: dt.datetime
    now_ist: dt.datetime
    ist_date: str
    scan_summary: ScanSummary | None = None
    network_attempts: int = 0


def get_system_boot_timestamp() -> float:
    """Return actual OS boot time as a UTC epoch timestamp via psutil.boot_time()."""
    return float(psutil.boot_time())


def default_network_probe(host: str, port: int, timeout_seconds: float) -> bool:
    """Perform a bounded TCP connection test to verify outbound network readiness."""
    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return True
    except OSError:
        return False


def wait_for_network_readiness(
    probe_fn: NetworkProbe | None = None,
    *,
    host: str = "boards-api.greenhouse.io",
    port: int = 443,
    retries: int = 3,
    delay_seconds: float = 5.0,
    timeout_seconds: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[bool, int]:
    """Check network readiness with bounded retries and delays. Returns (ready, attempts_made)."""
    fn = probe_fn or default_network_probe
    total_attempts = max(1, retries + 1)
    for attempt in range(1, total_attempts + 1):
        if fn(host, port, timeout_seconds):
            return True, attempt
        if attempt < total_attempts and delay_seconds > 0:
            sleep_fn(delay_seconds)
    return False, total_attempts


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
    network_probe_fn: NetworkProbe | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    db_path: Path | None = None,
    lock_path: Path | None = None,
    settings: Settings | None = None,
    profiles: ProfilesConfig | None = None,
    companies: CompaniesRegistry | None = None,
    adapters: list[SourceAdapter] | None = None,
) -> StartupDecision:
    """Execute `job-radar startup`: boot-time check -> lock -> daily ledger -> network readiness -> bounded scan."""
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
        logger.info("Startup decision=%s: %s", status_code, reason)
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
        logger.warning("Startup skipped due to active process lock: %s", exc)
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
                msg = (
                    f"Daily startup scan already attempted for {ist_date} "
                    f"(scan #{existing_attempt['id']}, status={existing_attempt['status']})."
                )
                logger.info("Startup decision=skipped_already_attempted: %s", msg)
                return StartupDecision(
                    action="skipped_already_attempted",
                    reason=msg,
                    boot_time_utc=boot_utc,
                    boot_time_ist=boot_ist,
                    now_ist=now_ist,
                    ist_date=ist_date,
                )

            # Persist the daily attempt immediately so transient failures or offline boots
            # cannot cause endless reboot/retry loops.
            scan_id = repo.create_scan_run(
                trigger_type="startup",
                ist_date=ist_date,
                boot_time_utc=boot_utc.isoformat(),
                boot_time_ist=boot_ist.isoformat(),
                counts_as_daily_attempt=True,
                status="running",
            )

            ready, net_attempts = wait_for_network_readiness(
                probe_fn=network_probe_fn,
                host=cfg.app.network_check_host,
                port=cfg.app.network_check_port,
                retries=cfg.app.network_check_retries,
                delay_seconds=cfg.app.network_check_delay_seconds,
                timeout_seconds=cfg.app.network_check_timeout_seconds,
                sleep_fn=sleep_fn,
            )
            if not ready:
                err_msg = (
                    f"Network unavailable after {net_attempts} readiness check attempt(s) "
                    f"to {cfg.app.network_check_host}:{cfg.app.network_check_port}."
                )
                repo.finish_scan_run(
                    scan_id,
                    status="network_unavailable",
                    sources_total=0,
                    sources_succeeded=0,
                    sources_failed=0,
                    jobs_discovered=0,
                    jobs_new=0,
                    jobs_updated=0,
                    jobs_expired=0,
                    error_summary=err_msg,
                )
                logger.error("Startup scan #%s aborted: %s", scan_id, err_msg)
                return StartupDecision(
                    action="network_unavailable",
                    reason=err_msg,
                    boot_time_utc=boot_utc,
                    boot_time_ist=boot_ist,
                    now_ist=now_ist,
                    ist_date=ist_date,
                    network_attempts=net_attempts,
                )

            try:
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
            except Exception as exc:
                logger.exception("Unhandled exception during startup scan #%s", scan_id)
                repo.finish_scan_run(
                    scan_id,
                    status="failed",
                    sources_total=0,
                    sources_succeeded=0,
                    sources_failed=0,
                    jobs_discovered=0,
                    jobs_new=0,
                    jobs_updated=0,
                    jobs_expired=0,
                    error_summary=f"Unhandled exception: {exc}",
                )
                return StartupDecision(
                    action="failed",
                    reason=f"Startup scan #{scan_id} failed with exception: {exc}",
                    boot_time_utc=boot_utc,
                    boot_time_ist=boot_ist,
                    now_ist=now_ist,
                    ist_date=ist_date,
                    network_attempts=net_attempts,
                )

            logger.info(
                "Startup scan #%s finished (%s): %s discovered, %s new, %s updated",
                scan_id,
                summary.status,
                summary.jobs_discovered,
                summary.jobs_new,
                summary.jobs_updated,
            )
            return StartupDecision(
                action="scanned",
                reason=f"Completed daily startup scan #{scan_id} ({summary.status}).",
                boot_time_utc=boot_utc,
                boot_time_ist=boot_ist,
                now_ist=now_ist,
                ist_date=ist_date,
                scan_summary=summary,
                network_attempts=net_attempts,
            )
        finally:
            conn.close()
    finally:
        lock.release()
