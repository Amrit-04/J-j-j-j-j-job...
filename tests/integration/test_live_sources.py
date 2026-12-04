"""Optional live network tests (run manually with: pytest -m live)."""

from __future__ import annotations

import pytest

from job_radar.adapters import AshbyAdapter, GreenhouseAdapter, LeverAdapter, SafeHttpClient
from job_radar.models.job import AdapterStatus


@pytest.mark.live
async def test_live_greenhouse_lever_ashby_boards() -> None:
    async with SafeHttpClient() as client:
        gh = GreenhouseAdapter(board_token="groww", company_name="Groww", http_client=client, company_country="IN")
        lv = LeverAdapter(site="cred", company_name="CRED", http_client=client, company_country="IN")
        ab = AshbyAdapter(board_name="sarvam", company_name="Sarvam AI", http_client=client, company_country="IN")

        r_gh = await gh.discover_jobs()
        r_lv = await lv.discover_jobs()
        r_ab = await ab.discover_jobs()

    assert r_gh.health.status == AdapterStatus.HEALTHY
    assert r_lv.health.status == AdapterStatus.HEALTHY
    assert r_ab.health.status == AdapterStatus.HEALTHY
    assert len(r_gh.jobs) > 0
    assert len(r_lv.jobs) > 0
    assert len(r_ab.jobs) > 0
