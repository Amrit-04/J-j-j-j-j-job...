"""Deduplication package."""

from job_radar.deduplication.dedupe import (
    build_canonical_key,
    locations_compatible,
    normalize_company_name,
    normalize_job_title,
)

__all__ = [
    "build_canonical_key",
    "locations_compatible",
    "normalize_company_name",
    "normalize_job_title",
]
