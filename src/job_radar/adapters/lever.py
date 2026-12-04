"""Lever public Postings API adapter (supports Global and EU endpoints + pagination)."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.adapters.http_client import HttpFetchError, SafeHttpClient
from job_radar.models.job import AdapterStatus, NormalizedJob, RemoteEligibility
from job_radar.normalizers.job_normalizer import normalize_employment_type, normalize_job

LEVER_GLOBAL_BASE = "https://api.lever.co"
LEVER_EU_BASE = "https://api.eu.lever.co"


def _lever_dt(created_at: Any) -> dt.datetime | None:
    if isinstance(created_at, (int, float)) and created_at > 0:
        # Lever timestamps are milliseconds since epoch
        seconds = created_at / 1000.0 if created_at > 1e11 else float(created_at)
        return dt.datetime.fromtimestamp(seconds, tz=dt.UTC)
    return None


class LeverAdapter(SourceAdapter):
    """Adapter for Lever Postings API v0 (/v0/postings/{site}?mode=json)."""

    adapter_name = "lever"

    def __init__(
        self,
        *,
        site: str,
        company_name: str,
        http_client: SafeHttpClient,
        region: str = "global",
        company_country: str | None = None,
        base_url: str | None = None,
        page_size: int = 100,
    ) -> None:
        super().__init__(source_key=f"lever:{site}")
        self.site = site
        self.company_name = company_name
        self.http_client = http_client
        self.region = region.lower()
        self.company_country = company_country
        if base_url:
            self.base_url = base_url.rstrip("/")
        else:
            self.base_url = LEVER_EU_BASE if self.region == "eu" else LEVER_GLOBAL_BASE
        self.page_size = max(1, min(page_size, 100))

    def page_url(self, skip: int = 0) -> str:
        return f"{self.base_url}/v0/postings/{self.site}?mode=json&skip={skip}&limit={self.page_size}"

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        ext_id = str(raw.get("id") or "").strip()
        title = str(raw.get("text") or "").strip()

        cats = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
        location = (str(cats.get("location") or "").strip()) or None
        all_locs = cats.get("allLocations")
        if not location and isinstance(all_locs, list) and all_locs:
            location = ", ".join(str(x).strip() for x in all_locs if x) or None

        department_parts = [
            str(cats.get("department")).strip() if cats.get("department") else "",
            str(cats.get("team")).strip() if cats.get("team") else "",
        ]
        department = " / ".join(p for p in department_parts if p) or None

        commitment = cats.get("commitment")
        emp_type = normalize_employment_type(
            str(commitment) if commitment else None, title
        )

        # Assemble full description HTML and plain text from Lever sections
        html_parts: list[str] = []
        if isinstance(raw.get("description"), str) and raw["description"].strip():
            html_parts.append(raw["description"])
        lists = raw.get("lists")
        if isinstance(lists, list):
            for section in lists:
                if not isinstance(section, dict):
                    continue
                heading = str(section.get("text") or "").strip()
                content = str(section.get("content") or "").strip()
                if heading:
                    html_parts.append(f"<h3>{heading}</h3>")
                if content:
                    html_parts.append(f"<ul>{content}</ul>" if "<li" in content and "<ul" not in content else content)
        if isinstance(raw.get("additional"), str) and raw["additional"].strip():
            html_parts.append(raw["additional"])

        desc_html = "\n".join(html_parts).strip() or None

        plain_parts: list[str] = []
        if isinstance(raw.get("descriptionPlain"), str) and raw["descriptionPlain"].strip():
            plain_parts.append(raw["descriptionPlain"].strip())
        if isinstance(raw.get("additionalPlain"), str) and raw["additionalPlain"].strip():
            plain_parts.append(raw["additionalPlain"].strip())
        desc_plain = "\n\n".join(plain_parts).strip() or None

        workplace = str(raw.get("workplaceType") or "").strip().lower()
        is_remote: bool | None = None
        if workplace == "remote":
            is_remote = True
        elif workplace in ("onsite", "on-site", "hybrid"):
            is_remote = False

        salary_range = raw.get("salaryRange") if isinstance(raw.get("salaryRange"), dict) else {}
        sal_min = salary_range.get("min")
        sal_max = salary_range.get("max")
        sal_curr = salary_range.get("currency")
        sal_period = salary_range.get("interval")

        app_url = raw.get("applyUrl") or raw.get("hostedUrl")
        source_url = raw.get("hostedUrl") or self.page_url(0)

        job = NormalizedJob(
            external_id=ext_id,
            source="lever",
            source_board=self.site,
            source_url=str(source_url),
            company=self.company_name,
            title=title,
            department=department,
            description_html=desc_html,
            description_text=desc_plain,
            location=location,
            is_remote=is_remote,
            remote_eligibility=(
                RemoteEligibility.HYBRID if workplace == "hybrid" else RemoteEligibility.UNKNOWN
            ),
            employment_type=emp_type,
            salary_min=float(sal_min) if isinstance(sal_min, (int, float)) else None,
            salary_max=float(sal_max) if isinstance(sal_max, (int, float)) else None,
            salary_currency=str(sal_curr).upper() if sal_curr else None,
            salary_period=str(sal_period).lower() if sal_period else None,
            posted_at=_lever_dt(raw.get("createdAt")),
            application_url=str(app_url) if isinstance(app_url, str) else None,
            raw_metadata={
                "workplaceType": raw.get("workplaceType"),
                "allLocations": all_locs,
                "hostedUrl": raw.get("hostedUrl"),
            },
        )
        return normalize_job(job, company_country=self.company_country)

    async def discover_jobs(
        self,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> DiscoveryResult:
        all_jobs: list[NormalizedJob] = []
        skip = 0
        latest_etag = etag
        latest_lm = last_modified
        last_status: int | None = None

        for _page in range(25):  # bounded pagination guard (up to 2500 postings)
            url = self.page_url(skip)
            try:
                resp = await self.http_client.get_text(
                    url,
                    etag=etag if skip == 0 else None,
                    last_modified=last_modified if skip == 0 else None,
                    expected_types=("application/json", "text/json", "text/plain"),
                )
            except (HttpFetchError, ValueError) as exc:
                health = self._record_health(
                    status=AdapterStatus.UNAVAILABLE,
                    company=self.company_name,
                    board_identifier=self.site,
                    http_status=getattr(exc, "status_code", None),
                    message=str(exc),
                )
                return DiscoveryResult(source_key=self.source_key, health=health)

            last_status = resp.status_code
            if skip == 0 and resp.not_modified:
                health = self._record_health(
                    status=AdapterStatus.HEALTHY,
                    company=self.company_name,
                    board_identifier=self.site,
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

            if skip == 0:
                latest_etag = resp.etag
                latest_lm = resp.last_modified

            try:
                payload = json.loads(resp.text)
            except json.JSONDecodeError as exc:
                health = self._record_health(
                    status=AdapterStatus.DEGRADED,
                    company=self.company_name,
                    board_identifier=self.site,
                    http_status=resp.status_code,
                    message=f"Malformed JSON from Lever: {exc}",
                )
                return DiscoveryResult(source_key=self.source_key, health=health)

            if not isinstance(payload, list):
                health = self._record_health(
                    status=AdapterStatus.DEGRADED,
                    company=self.company_name,
                    board_identifier=self.site,
                    http_status=resp.status_code,
                    message="Unexpected Lever response shape (expected JSON array)",
                )
                return DiscoveryResult(source_key=self.source_key, health=health)

            for item in payload:
                if not isinstance(item, dict):
                    continue
                try:
                    norm = self.normalize_job(item)
                    if self.validate_job(norm):
                        all_jobs.append(norm)
                except Exception:
                    continue

            if len(payload) < self.page_size:
                break
            skip += self.page_size

        health = self._record_health(
            status=AdapterStatus.HEALTHY,
            company=self.company_name,
            board_identifier=self.site,
            http_status=last_status,
            message=f"Fetched {len(all_jobs)} jobs",
            jobs_found=len(all_jobs),
        )
        return DiscoveryResult(
            source_key=self.source_key,
            jobs=all_jobs,
            health=health,
            authoritative=True,
            etag=latest_etag,
            last_modified=latest_lm,
        )
