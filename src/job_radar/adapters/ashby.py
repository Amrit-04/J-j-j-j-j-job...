"""Ashby public Job Posting API adapter."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.adapters.http_client import HttpFetchError, SafeHttpClient
from job_radar.models.job import AdapterStatus, NormalizedJob, RemoteEligibility
from job_radar.normalizers.job_normalizer import normalize_employment_type, normalize_job


def _parse_dt(value: Any) -> dt.datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    except ValueError:
        return None


class AshbyAdapter(SourceAdapter):
    """Adapter for https://api.ashbyhq.com/posting-api/job-board/{JOB_BOARD_NAME}?includeCompensation=true."""

    adapter_name = "ashby"

    def __init__(
        self,
        *,
        board_name: str,
        company_name: str,
        http_client: SafeHttpClient,
        company_country: str | None = None,
        base_url: str = "https://api.ashbyhq.com",
    ) -> None:
        super().__init__(source_key=f"ashby:{board_name}")
        self.board_name = board_name
        self.company_name = company_name
        self.http_client = http_client
        self.company_country = company_country
        self.base_url = base_url.rstrip("/")

    @property
    def endpoint_url(self) -> str:
        return f"{self.base_url}/posting-api/job-board/{self.board_name}?includeCompensation=true"

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        ext_id = str(raw.get("id") or "").strip()
        title = str(raw.get("title") or "").strip()

        dept_parts = [
            str(raw.get("department")).strip() if raw.get("department") else "",
            str(raw.get("team")).strip() if raw.get("team") else "",
        ]
        department = " / ".join(p for p in dept_parts if p) or None

        loc_parts: list[str] = []
        if isinstance(raw.get("location"), str) and raw["location"].strip():
            loc_parts.append(raw["location"].strip())
        sec = raw.get("secondaryLocations")
        if isinstance(sec, list):
            for entry in sec:
                if isinstance(entry, dict) and entry.get("location"):
                    loc_parts.append(str(entry["location"]).strip())
                elif isinstance(entry, str) and entry.strip():
                    loc_parts.append(entry.strip())
        location = "; ".join(dict.fromkeys(loc_parts)) or None

        is_remote = raw.get("isRemote") if isinstance(raw.get("isRemote"), bool) else None
        workplace = str(raw.get("workplaceType") or "").strip().lower()
        remote_elig = RemoteEligibility.UNKNOWN
        if workplace == "hybrid":
            remote_elig = RemoteEligibility.HYBRID
            if is_remote is None:
                is_remote = False

        emp_type = normalize_employment_type(
            str(raw.get("employmentType")) if raw.get("employmentType") else None,
            title,
        )

        # Compensation extraction when explicitly disclosed
        sal_min: float | None = None
        sal_max: float | None = None
        sal_curr: str | None = None
        sal_period: str | None = None
        comp = raw.get("compensation")
        if isinstance(comp, dict):
            comps = comp.get("summaryComponents")
            if isinstance(comps, list):
                for item in comps:
                    if not isinstance(item, dict):
                        continue
                    if item.get("compensationType") in ("Salary", None):
                        if isinstance(item.get("minValue"), (int, float)):
                            sal_min = float(item["minValue"])
                        if isinstance(item.get("maxValue"), (int, float)):
                            sal_max = float(item["maxValue"])
                        if item.get("currencyCode"):
                            sal_curr = str(item["currencyCode"]).upper()
                        if item.get("interval"):
                            sal_period = str(item["interval"]).lower()
                        if sal_min is not None or sal_max is not None:
                            break

        app_url = raw.get("applyUrl") or raw.get("jobUrl")
        desc_html = raw.get("descriptionHtml") if isinstance(raw.get("descriptionHtml"), str) else None
        desc_plain = (
            raw.get("descriptionPlain") if isinstance(raw.get("descriptionPlain"), str) else None
        )

        job = NormalizedJob(
            external_id=ext_id,
            source="ashby",
            source_board=self.board_name,
            source_url=str(raw.get("jobUrl") or self.endpoint_url),
            company=self.company_name,
            title=title,
            department=department,
            description_html=desc_html,
            description_text=desc_plain,
            location=location,
            is_remote=is_remote,
            remote_eligibility=remote_elig,
            employment_type=emp_type,
            salary_min=sal_min,
            salary_max=sal_max,
            salary_currency=sal_curr,
            salary_period=sal_period,
            posted_at=_parse_dt(raw.get("publishedAt")),
            application_url=str(app_url) if isinstance(app_url, str) else None,
            raw_metadata={
                "workplaceType": raw.get("workplaceType"),
                "compensation": comp,
            },
        )
        return normalize_job(job, company_country=self.company_country)

    async def discover_jobs(
        self,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> DiscoveryResult:
        try:
            resp = await self.http_client.get_text(
                self.endpoint_url,
                etag=etag,
                last_modified=last_modified,
                expected_types=("application/json", "text/json", "text/plain"),
            )
        except (HttpFetchError, ValueError) as exc:
            health = self._record_health(
                status=AdapterStatus.UNAVAILABLE,
                company=self.company_name,
                board_identifier=self.board_name,
                http_status=getattr(exc, "status_code", None),
                message=str(exc),
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        if resp.not_modified:
            health = self._record_health(
                status=AdapterStatus.HEALTHY,
                company=self.company_name,
                board_identifier=self.board_name,
                http_status=304,
                message="Not modified (304)",
            )
            return DiscoveryResult(
                source_key=self.source_key,
                health=health,
                not_modified=True,
                etag=resp.etag,
                last_modified=resp.last_modified,
            )

        try:
            payload = json.loads(resp.text)
        except json.JSONDecodeError as exc:
            health = self._record_health(
                status=AdapterStatus.DEGRADED,
                company=self.company_name,
                board_identifier=self.board_name,
                http_status=resp.status_code,
                message=f"Malformed JSON from Ashby: {exc}",
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            health = self._record_health(
                status=AdapterStatus.DEGRADED,
                company=self.company_name,
                board_identifier=self.board_name,
                http_status=resp.status_code,
                message="Unexpected Ashby payload shape (missing 'jobs' list)",
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        jobs: list[NormalizedJob] = []
        for item in payload["jobs"]:
            if not isinstance(item, dict):
                continue
            try:
                norm = self.normalize_job(item)
                if self.validate_job(norm):
                    jobs.append(norm)
            except Exception:
                continue

        health = self._record_health(
            status=AdapterStatus.HEALTHY,
            company=self.company_name,
            board_identifier=self.board_name,
            http_status=resp.status_code,
            message=f"Fetched {len(jobs)} jobs",
            jobs_found=len(jobs),
        )
        return DiscoveryResult(
            source_key=self.source_key,
            jobs=jobs,
            health=health,
            authoritative=True,
            etag=resp.etag,
            last_modified=resp.last_modified,
        )
