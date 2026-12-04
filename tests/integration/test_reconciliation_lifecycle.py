"""Regression tests for collection pipeline reconciliation, empty responses, and source validation."""

from __future__ import annotations

from pathlib import Path

import httpx

from job_radar.adapters import GreenhouseAdapter, LeverAdapter, RssFeedAdapter, SafeHttpClient
from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.collectors.pipeline import execute_scan, validate_configured_sources
from job_radar.config import CompaniesRegistry, CompanyEntry, HttpConfig, LifecycleConfig, Settings
from job_radar.database import JobRepository, init_db, open_connection
from job_radar.models.job import AdapterStatus, JobLifecycleStatus, NormalizedJob
from job_radar.normalizers import normalize_job


def _make_job(ext_id: str, title: str = "Backend Engineer") -> NormalizedJob:
    return normalize_job(
        NormalizedJob(
            external_id=ext_id,
            source="greenhouse",
            company="Groww",
            title=title,
            location="Bengaluru, India",
            description_text="Python and PostgreSQL.",
            application_url=f"https://boards.greenhouse.io/groww/jobs/{ext_id}",
        )
    )


class _ScriptedAdapter(SourceAdapter):
    adapter_name = "greenhouse"

    def __init__(self, source_key: str = "greenhouse:groww") -> None:
        super().__init__(source_key=source_key)
        self.next_result: DiscoveryResult | None = None

    def normalize_job(self, raw):
        raise NotImplementedError

    async def discover_jobs(self, *, etag=None, last_modified=None) -> DiscoveryResult:
        assert self.next_result is not None
        return self.next_result


async def test_empty_authoritative_response_advances_expiration_while_failures_do_not(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "reconcile.db")
    conn = open_connection(db_path)
    cfg = Settings(
        lifecycle=LifecycleConfig(
            potentially_expired_after_missing_scans=2,
            expired_after_missing_scans=3,
        )
    )
    adapter = _ScriptedAdapter("greenhouse:groww")
    repo = JobRepository(conn)

    try:
        # Scan 1: authoritative response with 1 job
        s1 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        adapter.next_result = DiscoveryResult(
            source_key="greenhouse:groww",
            jobs=[_make_job("g-1")],
            health=adapter._record_health(status=AdapterStatus.HEALTHY, jobs_found=1),
            authoritative=True,
        )
        await execute_scan(scan_id=s1, repo=repo, settings=cfg, adapters=[adapter])
        assert repo.get_job_detail(1)["status"] == JobLifecycleStatus.NEW.value

        # Scan 2: 304 Not Modified -> MUST NOT advance expiration
        s2 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        adapter.next_result = DiscoveryResult(
            source_key="greenhouse:groww",
            jobs=[],
            health=adapter._record_health(status=AdapterStatus.HEALTHY, http_status=304),
            not_modified=True,
            authoritative=False,
        )
        await execute_scan(scan_id=s2, repo=repo, settings=cfg, adapters=[adapter])
        assert repo.get_job_detail(1)["missing_scan_count"] == 0

        # Scan 3: Failed / malformed response -> MUST NOT advance expiration
        s3 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        adapter.next_result = DiscoveryResult(
            source_key="greenhouse:groww",
            jobs=[],
            health=adapter._record_health(status=AdapterStatus.DEGRADED, message="Malformed JSON"),
            authoritative=False,
        )
        await execute_scan(scan_id=s3, repo=repo, settings=cfg, adapters=[adapter])
        assert repo.get_job_detail(1)["missing_scan_count"] == 0

        # Scan 4: Authoritative empty list (1st absence) -> retained, missing_scan_count=1
        s4 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        adapter.next_result = DiscoveryResult(
            source_key="greenhouse:groww",
            jobs=[],
            health=adapter._record_health(status=AdapterStatus.HEALTHY, jobs_found=0),
            authoritative=True,
        )
        await execute_scan(scan_id=s4, repo=repo, settings=cfg, adapters=[adapter])
        d4 = repo.get_job_detail(1)
        assert d4["missing_scan_count"] == 1
        assert d4["status"] == JobLifecycleStatus.NEW.value

        # Scan 5: Authoritative empty list (2nd absence) -> POTENTIALLY_EXPIRED
        s5 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        await execute_scan(scan_id=s5, repo=repo, settings=cfg, adapters=[adapter])
        d5 = repo.get_job_detail(1)
        assert d5["missing_scan_count"] == 2
        assert d5["status"] == JobLifecycleStatus.POTENTIALLY_EXPIRED.value

        # Scan 6: Authoritative empty list (3rd absence) -> EXPIRED
        s6 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        await execute_scan(scan_id=s6, repo=repo, settings=cfg, adapters=[adapter])
        d6 = repo.get_job_detail(1)
        assert d6["missing_scan_count"] == 3
        assert d6["status"] == JobLifecycleStatus.EXPIRED.value

        # Scan 7: Job reappears -> restored to EXISTING with missing_scan_count=0
        s7 = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")
        adapter.next_result = DiscoveryResult(
            source_key="greenhouse:groww",
            jobs=[_make_job("g-1")],
            health=adapter._record_health(status=AdapterStatus.HEALTHY, jobs_found=1),
            authoritative=True,
        )
        await execute_scan(scan_id=s7, repo=repo, settings=cfg, adapters=[adapter])
        d7 = repo.get_job_detail(1)
        assert d7["status"] == JobLifecycleStatus.EXISTING.value
        assert d7["missing_scan_count"] == 0
    finally:
        conn.close()


async def test_partial_pagination_failure_and_malformed_rss_are_never_authoritative() -> None:
    def lever_handler(request: httpx.Request) -> httpx.Response:
        if "skip=0" in str(request.url):
            return httpx.Response(
                200,
                json=[{"id": "1", "text": "Backend Engineer", "categories": {"location": "Bengaluru"}}],
            )
        return httpx.Response(500, text="server error")

    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(lever_handler),
    ) as client:
        lv = LeverAdapter(site="acme", company_name="Acme", http_client=client, page_size=1)
        res = await lv.discover_jobs()
    assert res.health.status == AdapterStatus.UNAVAILABLE
    assert res.authoritative is False

    def bad_rss_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not an rss feed</html>", headers={"content-type": "text/xml"})

    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(bad_rss_handler),
    ) as client:
        rss = RssFeedAdapter(feed_url="https://jobs.example/feed.xml", company_name="Ex", http_client=client)
        res_rss = await rss.discover_jobs()
    assert res_rss.health.status == AdapterStatus.DEGRADED
    assert res_rss.authoritative is False

    def empty_gh_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jobs": []})

    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(empty_gh_handler),
    ) as client:
        gh = GreenhouseAdapter(board_token="emptyco", company_name="EmptyCo", http_client=client)
        res_gh = await gh.discover_jobs()
    assert res_gh.health.status == AdapterStatus.HEALTHY
    assert res_gh.authoritative is True
    assert res_gh.jobs == []


async def test_validate_configured_sources_groups_by_provider_and_shows_disabled(tmp_path: Path) -> None:
    reg = CompaniesRegistry(
        companies=[
            CompanyEntry(
                name="EmptyCo",
                careers_url="https://empty.example/careers",
                ats_provider="greenhouse",
                board_identifier="emptyco",
                verification_evidence="API test",
                date_last_checked="2026-12-04",
                enabled=True,
            ),
            CompanyEntry(
                name="PausedCo",
                careers_url="https://paused.example/careers",
                ats_provider="lever",
                board_identifier="pausedco",
                verification_evidence="API test",
                date_last_checked="2026-12-04",
                enabled=False,
                notes="Paused due to board migration",
            ),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jobs": []})

    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(handler),
    ) as client:
        report = await validate_configured_sources(
            companies=reg,
            http_client=client,
            db_path=tmp_path / "val.db",
        )

    assert report["provider_summary"]["greenhouse"]["healthy"] == 1
    assert len(report["disabled"]) == 1
    assert report["disabled"][0]["reason"] == "Paused due to board migration"
