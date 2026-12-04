"""Job classification helpers wrapping the profile scoring categories."""

from __future__ import annotations

from job_radar.config import ProfilesConfig
from job_radar.models.job import NormalizedJob
from job_radar.scoring.engine import score_and_classify_job


def classify_job(job: NormalizedJob, profiles_cfg: ProfilesConfig) -> list[str]:
    """Return matching career category IDs for a normalized job."""
    return score_and_classify_job(job, profiles_cfg).categories
