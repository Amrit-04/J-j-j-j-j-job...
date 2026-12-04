"""Greenhouse public Job Board API adapter."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.adapters.http_client import HttpFetchError, SafeHttpClient
from job_radar.models.job import AdapterStatus, NormalizedJob
from job_radar.normalizers.job_normalizer import normalize_job


def _parse_iso_dt(value: Any) -> dt.datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    except ValueError:
        return None


class GreenhouseAdapter(SourceAdapter):
    """Adapter for https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true."""

    adapter_name = "greenhouse"

    def __init__(
        self,
        *,
        board_token: str,
        company_name: str,
        http_client: SafeHttpClient,
        company_country: str | None = None,
        base_url: str = "https://boards-api.greenhouse.io",
    ) -> None:
        super().__init__(source_key=f"greenhouse:{board_token}")
        self.board_token = board_token
        self.company_name = company_name
        self.http_client = http_client
        self.company_country = company_country
        self.base_url = base_url.rstrip("/")

    @property
    def endpoint_url(self) -> str:
        return f"{self.base_url}/v1/boards/{self.board_token}/jobs?content=true"

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        ext_id = str(raw.get("id") or raw.get("internal_job_id") or "").strip()
        title = str(raw.get("title") or "").strip()
        loc_obj = raw.get("location")
        location = (
            str(loc_obj.get("name") or "").strip()
            if isinstance(loc_obj, dict)
            else (str(loc_obj).strip() if loc_obj else None)
        ) or None

        departments = raw.get("departments")
        dept: str | None = None
        if isinstance(departments, list) and departments:
            names = [
                str(d.get("name")).strip()
                for d in departments
                if isinstance(d, dict) and d.get("name")
            ]
            dept = ", ".join(names) or None

        content_html = raw.get("content")
        if not isinstance(content_html, str):
            content_html = None

        app_url = raw.get("absolute_url")
        if not isinstance(app_url, str) or not app_url.strip():
            app_url = None

        posted_at = _parse_iso_dt(raw.get("first_published")) or _parse_iso_dt(
            raw.get("updated_at")
        )

        # Extract employment type only if explicitly present in metadata
        emp_type: str | None = None
        metadata = raw.get("metadata")
        if isinstance(metadata, list):
            for entry in metadata:
                if not isinstance(entry, dict):
                    continue
                m_name = str(entry.get("name") or "").lower()
                if "employment" in m_name or "job type" in m_name:
                    val = entry.get("value")
                    if isinstance(val, str) and val.strip():
                        emp_type = val.strip().lower().replace(" ", "_").replace("-", "_")

        job = NormalizedJob(
            external_id=ext_id,
            source="greenhouse",
            source_board=self.board_token,
            source_url=self.endpoint_url,
            company=self.company_name,
            title=title,
            department=dept,
            description_html=content_html,
            location=location,
            employment_type=emp_type,
            posted_at=posted_at,
            application_url=app_url,
            raw_metadata={
                "internal_job_id": raw.get("internal_job_id"),
                "requisition_id": raw.get("requisition_id"),
                "updated_at": raw.get("updated_at"),
                "metadata": metadata,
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
                board_identifier=self.board_token,
                http_status=getattr(exc, "status_code", None),
                message=str(exc),
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        if resp.not_modified:
            health = self._record_health(
                status=AdapterStatus.HEALTHY,
                company=self.company_name,
                board_identifier=self.board_token,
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
                board_identifier=self.board_token,
                http_status=resp.status_code,
                message=f"Malformed JSON from Greenhouse: {exc}",
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            health = self._record_health(
                status=AdapterStatus.DEGRADED,
                company=self.company_name,
                board_identifier=self.board_token,
                http_status=resp.status_code,
                message="Unexpected Greenhouse payload shape (missing 'jobs' list)",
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
            board_identifier=self.board_token,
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
