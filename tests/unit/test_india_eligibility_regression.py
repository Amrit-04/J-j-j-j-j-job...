"""Regression tests for conservative India eligibility classification (no HQ inference)."""

from __future__ import annotations

import pytest

from job_radar.filters.india import analyze_location_and_remote
from job_radar.models.job import NormalizedJob, RemoteEligibility
from job_radar.normalizers import normalize_job


@pytest.mark.parametrize(
    ("location", "description", "company_country", "expected_eligible", "expected_remote"),
    [
        ("Bengaluru, India", "Backend engineer role.", "US", True, RemoteEligibility.ON_SITE),
        ("Pune, India", "Software engineer.", "IN", True, RemoteEligibility.ON_SITE),
        ("Remote - India", "Work from home.", "US", True, RemoteEligibility.REMOTE_INDIA),
        ("Remote", "Remote within India.", "US", True, RemoteEligibility.REMOTE_INDIA),
        (
            "Remote - Worldwide",
            "Fully distributed team; open to candidates in India and Europe.",
            "US",
            True,
            RemoteEligibility.REMOTE_WORLDWIDE,
        ),
        (
            "Remote - Worldwide",
            "Work from anywhere with async engineering.",
            "US",
            None,
            RemoteEligibility.REMOTE_WORLDWIDE,
        ),
        ("Remote", "Fully remote engineering role.", "US", None, RemoteEligibility.UNKNOWN),
        # Unqualified remote at an Indian-headquartered company MUST remain unconfirmed!
        ("Remote", "Engineering role.", "IN", None, RemoteEligibility.UNKNOWN),
        ("Remote - US only", "Distributed US team.", "US", False, RemoteEligibility.REMOTE_REGION),
        ("Remote - UK only", "UK based remote.", "GB", False, RemoteEligibility.REMOTE_REGION),
        ("London, UK", "On-site London role.", "IN", False, RemoteEligibility.ON_SITE),
        # Missing location at an Indian-headquartered company MUST remain unconfirmed!
        (None, "Generic job description without location.", "IN", None, RemoteEligibility.UNKNOWN),
        ("", "No location disclosed.", "IN", None, RemoteEligibility.UNKNOWN),
        # APAC remote without India explicitly mentioned -> unconfirmed
        ("Remote - APAC", "Serving Asia-Pacific timezone.", "US", None, RemoteEligibility.REMOTE_REGION),
        # Worldwide remote with US-only restriction -> not eligible
        (
            "Remote - Worldwide",
            "Candidates must be authorized to work in the United States (US only).",
            "US",
            False,
            RemoteEligibility.REMOTE_REGION,
        ),
        # India mentioned in description for context, NOT work eligibility -> unconfirmed
        (
            "Remote - Worldwide",
            "Our product serves millions of users in India and collaborates with our India sales office.",
            "US",
            None,
            RemoteEligibility.REMOTE_WORLDWIDE,
        ),
        # Indian company advertising a role explicitly restricted to another country -> not eligible
        (
            "Remote - US only",
            "Hiring in US timezones only.",
            "IN",
            False,
            RemoteEligibility.REMOTE_REGION,
        ),
    ],
)
def test_india_eligibility_classification_matrix(
    location: str | None,
    description: str,
    company_country: str,
    expected_eligible: bool | None,
    expected_remote: RemoteEligibility,
) -> None:
    analysis = analyze_location_and_remote(
        location,
        description,
        company_country=company_country,
    )
    assert analysis.india_eligible is expected_eligible
    assert analysis.remote_eligibility == expected_remote
    assert analysis.india_eligibility_reason


def test_normalizer_preserves_original_location_and_company_country_without_inventing() -> None:
    job = normalize_job(
        NormalizedJob(
            external_id="in-0",
            source="greenhouse",
            company="Groww",
            title="Software Engineer",
            location=None,
            description_text="Build scalable backend services.",
        ),
        company_country="IN",
    )
    assert job.location is None
    assert job.country is None
    assert job.india_eligible is None
    assert job.company_country == "IN"
