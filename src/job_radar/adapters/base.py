"""Base interface for all Job Radar source adapters."""

from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from job_radar.models.job import AdapterStatus, NormalizedJob, SourceHealth


@dataclass
class DiscoveryResult:
    source_key: str
    jobs: list[NormalizedJob] = field(default_factory=list)
    health: SourceHealth = field(
        default_factory=lambda: SourceHealth(source_key="unknown", adapter="unknown")
    )
    not_modified: bool = False
    authoritative: bool = False
    etag: str | None = None
    last_modified: str | None = None


class SourceAdapter(ABC):
    """Standard interface implemented by every job source adapter."""

    adapter_name: str = "base"

    def __init__(self, source_key: str) -> None:
        self.source_key = source_key
        self._last_status = SourceHealth(
            source_key=source_key,
            adapter=self.adapter_name,
            status=AdapterStatus.UNCONFIGURED,
        )

    @abstractmethod
    async def discover_jobs(
        self,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> DiscoveryResult:
        """Fetch raw listings from the source and return normalized, validated jobs."""

    @abstractmethod
    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        """Map one raw source payload into a NormalizedJob."""

    def validate_job(self, job: NormalizedJob) -> bool:
        """Validate required normalized job fields without inventing missing data."""
        try:
            NormalizedJob.model_validate(job.model_dump())
        except ValidationError:
            return False
        return bool(job.external_id.strip() and job.title.strip() and job.company.strip())

    async def health_check(self) -> SourceHealth:
        """Run a lightweight check against the source and update internal status."""
        result = await self.discover_jobs()
        self._last_status = result.health
        return result.health

    def get_source_status(self) -> SourceHealth:
        """Return the most recent SourceHealth snapshot for this adapter instance."""
        return self._last_status

    def _record_health(
        self,
        *,
        status: AdapterStatus,
        company: str | None = None,
        board_identifier: str | None = None,
        http_status: int | None = None,
        message: str | None = None,
        jobs_found: int = 0,
    ) -> SourceHealth:
        health = SourceHealth(
            source_key=self.source_key,
            adapter=self.adapter_name,
            company=company,
            board_identifier=board_identifier,
            status=status,
            http_status=http_status,
            message=message,
            checked_at=dt.datetime.now(dt.UTC),
            jobs_found=jobs_found,
        )
        self._last_status = health
        return health
