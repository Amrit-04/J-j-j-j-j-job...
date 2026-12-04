"""Collection pipeline orchestrating adapters, normalization, scoring, and SQLite persistence."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from job_radar.adapters import (
    AshbyAdapter,
    DiscoveryResult,
    GreenhouseAdapter,
    JsonLdAdapter,
    LeverAdapter,
    RssFeedAdapter,
    SafeHttpClient,
    SourceAdapter,
)
from job_radar.config import (
    CompaniesRegistry,
    CompanyEntry,
    ProfilesConfig,
    Settings,
    load_companies,
    load_profiles,
    load_settings,
)
from job_radar.database import JobRepository, init_db, open_connection
from job_radar.models.job import AdapterStatus
from job_radar.scoring import score_and_classify_job

logger = logging.getLogger("job_radar.pipeline")


@dataclass
class ScanSummary:
    scan_id: int
    status: str
    sources_total: int
    sources_succeeded: int
    sources_failed: int
    jobs_discovered: int
    jobs_new: int
    jobs_updated: int
    jobs_expired: int
    errors: list[str]


def build_adapter_for_company(
    company: CompanyEntry,
    http_client: SafeHttpClient,
) -> SourceAdapter | None:
    provider = company.ats_provider.strip().lower()
    if provider == "greenhouse":
        return GreenhouseAdapter(
            board_token=company.board_identifier,
            company_name=company.name,
            http_client=http_client,
            company_country=company.country,
        )
    if provider in ("lever", "lever_eu"):
        region = "eu" if provider == "lever_eu" else "global"
        return LeverAdapter(
            site=company.board_identifier,
            company_name=company.name,
            http_client=http_client,
            region=region,
            company_country=company.country,
        )
    if provider == "ashby":
        return AshbyAdapter(
            board_name=company.board_identifier,
            company_name=company.name,
            http_client=http_client,
            company_country=company.country,
        )
    if provider == "jsonld":
        return JsonLdAdapter(
            page_url=company.board_identifier,
            company_name=company.name,
            http_client=http_client,
            company_country=company.country,
        )
    if provider in ("rss", "atom"):
        return RssFeedAdapter(
            feed_url=company.board_identifier,
            company_name=company.name,
            http_client=http_client,
            company_country=company.country,
        )
    logger.warning("Unsupported ATS provider %r for company %s", provider, company.name)
    return None


async def execute_scan(
    *,
    scan_id: int,
    repo: JobRepository,
    settings: Settings | None = None,
    profiles: ProfilesConfig | None = None,
    companies: CompaniesRegistry | None = None,
    adapters: list[SourceAdapter] | None = None,
) -> ScanSummary:
    """Run one full collection scan across all enabled sources and persist results."""
    cfg = settings or load_settings()
    prof_cfg = profiles or load_profiles()
    comp_reg = companies or load_companies()

    repo.sync_companies(comp_reg.companies)

    own_client: SafeHttpClient | None = None
    if adapters is None:
        own_client = SafeHttpClient(cfg.http)
        active_adapters: list[SourceAdapter] = []
        for entry in comp_reg.companies:
            if not entry.enabled:
                continue
            adp = build_adapter_for_company(entry, own_client)
            if adp is not None:
                active_adapters.append(adp)
    else:
        active_adapters = adapters

    try:
        cached_headers = {
            adp.source_key: repo.get_source_cache(adp.source_key) for adp in active_adapters
        }

        async def _run_one(adp: SourceAdapter) -> DiscoveryResult:
            etag, lm = cached_headers[adp.source_key]
            return await adp.discover_jobs(etag=etag, last_modified=lm)

        results: list[DiscoveryResult] = await asyncio.gather(
            *(_run_one(adp) for adp in active_adapters)
        )
    finally:
        if own_client is not None:
            await own_client.aclose()

    sources_total = len(results)
    sources_succeeded = 0
    sources_failed = 0
    jobs_discovered = 0
    jobs_new = 0
    jobs_updated = 0
    jobs_expired = 0
    errors: list[str] = []
    now_utc = dt.datetime.now(dt.UTC)

    authoritative_sources: list[str] = []

    for res in results:
        repo.upsert_source_health(
            res.health, etag=res.etag, last_modified=res.last_modified
        )
        if res.health.status != AdapterStatus.HEALTHY:
            sources_failed += 1
            errors.append(f"{res.source_key}: {res.health.message or res.health.status}")
            continue

        sources_succeeded += 1
        if res.not_modified:
            continue

        for job in res.jobs:
            jobs_discovered += 1
            scored = score_and_classify_job(job, prof_cfg)
            _, action = repo.upsert_job(
                scored,
                source_key=res.source_key,
                scan_id=scan_id,
                source_response_at=now_utc,
            )
            if action == "NEW":
                jobs_new += 1
            elif action == "UPDATED":
                jobs_updated += 1

        if res.authoritative:
            authoritative_sources.append(res.source_key)

    # Pass 2: Reconcile missing jobs only for authoritative complete responses after all sources upserted
    for src_key in authoritative_sources:
        jobs_expired += repo.reconcile_missing_jobs_for_source(
            source_key=src_key,
            scan_id=scan_id,
            potentially_expired_after=cfg.lifecycle.potentially_expired_after_missing_scans,
            expired_after=cfg.lifecycle.expired_after_missing_scans,
        )

    if sources_total == 0 or sources_failed == 0:
        final_status = "completed"
    elif sources_succeeded > 0:
        final_status = "partial"
    else:
        final_status = "failed"

    error_summary = "; ".join(errors[:10]) if errors else None
    repo.finish_scan_run(
        scan_id,
        status=final_status,
        sources_total=sources_total,
        sources_succeeded=sources_succeeded,
        sources_failed=sources_failed,
        jobs_discovered=jobs_discovered,
        jobs_new=jobs_new,
        jobs_updated=jobs_updated,
        jobs_expired=jobs_expired,
        error_summary=error_summary,
    )
    return ScanSummary(
        scan_id=scan_id,
        status=final_status,
        sources_total=sources_total,
        sources_succeeded=sources_succeeded,
        sources_failed=sources_failed,
        jobs_discovered=jobs_discovered,
        jobs_new=jobs_new,
        jobs_updated=jobs_updated,
        jobs_expired=jobs_expired,
        errors=errors,
    )


def run_manual_scan(
    *,
    db_path: Path | None = None,
    settings: Settings | None = None,
    profiles: ProfilesConfig | None = None,
    companies: CompaniesRegistry | None = None,
    adapters: list[SourceAdapter] | None = None,
    force: bool = False,
) -> ScanSummary:
    """Execute a manual scan using the exclusive process lock."""
    from zoneinfo import ZoneInfo

    from job_radar.database.locking import ProcessLock

    cfg = settings or load_settings()
    tz = ZoneInfo(cfg.app.timezone)
    ist_date = dt.datetime.now(dt.UTC).astimezone(tz).date().isoformat()
    resolved_db = init_db(db_path)

    with ProcessLock():
        conn = open_connection(resolved_db)
        try:
            repo = JobRepository(conn)
            scan_id = repo.create_scan_run(
                trigger_type="manual_force" if force else "manual",
                ist_date=ist_date,
                counts_as_daily_attempt=False,
                status="running",
            )
            return asyncio.run(
                execute_scan(
                    scan_id=scan_id,
                    repo=repo,
                    settings=cfg,
                    profiles=profiles,
                    companies=companies,
                    adapters=adapters,
                )
            )
        finally:
            conn.close()


async def validate_configured_sources(
    *,
    settings: Settings | None = None,
    companies: CompaniesRegistry | None = None,
    http_client: SafeHttpClient | None = None,
    persist_health: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Run health checks against all enabled sources and return grouped provider summary + disabled list."""
    cfg = settings or load_settings()
    comp_reg = companies or load_companies()
    own_client = http_client is None
    client = http_client or SafeHttpClient(cfg.http)
    results: list[dict[str, Any]] = []
    disabled: list[dict[str, Any]] = []
    provider_summary: dict[str, dict[str, int]] = {}

    try:
        active_pairs: list[tuple[CompanyEntry, SourceAdapter]] = []
        for c in comp_reg.companies:
            if not c.enabled:
                disabled.append(
                    {
                        "name": c.name,
                        "ats_provider": c.ats_provider,
                        "board_identifier": c.board_identifier,
                        "reason": c.notes or "Disabled in config/companies.json",
                    }
                )
                continue
            adp = build_adapter_for_company(c, client)
            if adp is not None:
                active_pairs.append((c, adp))

        healths = await asyncio.gather(*(adp.health_check() for _, adp in active_pairs))

        repo_conn = None
        if persist_health:
            resolved = init_db(db_path)
            repo_conn = open_connection(resolved)
        try:
            repo = JobRepository(repo_conn) if repo_conn else None
            if repo is not None:
                repo.sync_companies(comp_reg.companies)
            for (comp, _), h in zip(active_pairs, healths, strict=True):
                if repo is not None:
                    repo.upsert_source_health(h)
                prov = comp.ats_provider.lower()
                bucket = provider_summary.setdefault(
                    prov, {"total": 0, "healthy": 0, "failed": 0, "jobs_found": 0}
                )
                bucket["total"] += 1
                if h.status == AdapterStatus.HEALTHY:
                    bucket["healthy"] += 1
                else:
                    bucket["failed"] += 1
                bucket["jobs_found"] += h.jobs_found
                row = h.model_dump(mode="json")
                row["careers_url"] = comp.careers_url
                row["verification_evidence"] = comp.verification_evidence
                results.append(row)
        finally:
            if repo_conn is not None:
                repo_conn.close()
    finally:
        if own_client:
            await client.aclose()

    return {
        "checked_at": dt.datetime.now(dt.UTC).isoformat(),
        "results": results,
        "disabled": disabled,
        "provider_summary": provider_summary,
    }
