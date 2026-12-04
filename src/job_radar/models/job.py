"""Normalized job schema and related Pydantic models."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class RemoteEligibility(StrEnum):
    ON_SITE = "on_site"
    HYBRID = "hybrid"
    REMOTE_INDIA = "remote_india"
    REMOTE_WORLDWIDE = "remote_worldwide"
    REMOTE_REGION = "remote_region"
    UNKNOWN = "unknown"


class JobLifecycleStatus(StrEnum):
    NEW = "NEW"
    EXISTING = "EXISTING"
    UPDATED = "UPDATED"
    POTENTIALLY_EXPIRED = "POTENTIALLY_EXPIRED"
    EXPIRED = "EXPIRED"
    CLOSED = "CLOSED"


class ScoreTier(StrEnum):
    EXCELLENT = "Excellent"
    STRONG = "Strong"
    POSSIBLE = "Possible"
    LOW_PRIORITY = "Low priority"


class ScoreBreakdown(BaseModel):
    title: float = 0.0
    skills: float = 0.0
    description: float = 0.0
    location_remote: float = 0.0
    experience: float = 0.0


class ProfileScore(BaseModel):
    profile_id: str
    profile_name: str
    total_score: float
    tier: ScoreTier
    breakdown: ScoreBreakdown
    reasons: list[str] = Field(default_factory=list)
    matched_skills: list[str] = Field(default_factory=list)


class NormalizedJob(BaseModel):
    """Canonical job schema shared by every source adapter, storage, scoring, and export."""

    external_id: str
    source: str
    source_url: str | None = None
    canonical_url: str | None = None
    company: str
    title: str
    department: str | None = None
    description_html: str | None = None
    description_text: str | None = None
    location: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None
    is_remote: bool | None = None
    remote_eligibility: RemoteEligibility = RemoteEligibility.UNKNOWN
    employment_type: str | None = None
    experience_min: float | None = None
    experience_max: float | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    skills: list[str] = Field(default_factory=list)
    posted_at: datetime | None = None
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    application_url: str | None = None
    status: JobLifecycleStatus = JobLifecycleStatus.NEW
    categories: list[str] = Field(default_factory=list)
    profile_scores: dict[str, ProfileScore] = Field(default_factory=dict)

    # Additional internal tracking fields (non-invented metadata)
    company_country: str | None = None
    source_board: str | None = None
    description_fingerprint: str | None = None
    india_eligible: bool | None = None
    india_eligibility_reason: str | None = None
    seniority_flag: str | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class AdapterStatus(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    UNCONFIGURED = "unconfigured"


class SourceHealth(BaseModel):
    source_key: str
    adapter: str
    company: str | None = None
    board_identifier: str | None = None
    status: AdapterStatus = AdapterStatus.HEALTHY
    http_status: int | None = None
    message: str | None = None
    checked_at: datetime | None = None
    jobs_found: int = 0


class JobEventRecord(BaseModel):
    job_id: int
    event_type: str
    scan_id: int | None = None
    details: str | None = None
    created_at: datetime
