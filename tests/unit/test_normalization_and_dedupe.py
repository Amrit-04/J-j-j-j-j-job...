"""Tests for HTML sanitization, India location/remote filters, seniority, and deduplication."""

from __future__ import annotations

from pathlib import Path

from job_radar.database import JobRepository, init_db, open_connection
from job_radar.filters.india import analyze_location_and_remote, evaluate_seniority
from job_radar.models.job import NormalizedJob, RemoteEligibility
from job_radar.normalizers import normalize_job
from job_radar.security.html_sanitizer import sanitize_html


def test_html_sanitization_strips_scripts_and_events() -> None:
    dirty = '<p onclick="alert(1)">Hello</p><script>evil()</script><a href="javascript:alert(1)">Bad</a><a href="https://example.com">Good</a>'
    cleaned = sanitize_html(dirty) or ""
    assert "<script" not in cleaned.lower()
    assert "onclick" not in cleaned.lower()
    assert "javascript:" not in cleaned.lower()
    assert "https://example.com" in cleaned


def test_india_location_and_remote_eligibility_distinction() -> None:
    # Explicit Indian city
    a1 = analyze_location_and_remote("Bangalore, Karnataka, India")
    assert a1.city == "Bengaluru"
    assert a1.state == "Karnataka"
    assert a1.country == "IN"
    assert a1.india_eligible is True
    assert a1.remote_eligibility == RemoteEligibility.ON_SITE

    # Remote within India
    a2 = analyze_location_and_remote("Remote - India")
    assert a2.is_remote is True
    assert a2.india_eligible is True
    assert a2.remote_eligibility == RemoteEligibility.REMOTE_INDIA

    # Worldwide remote: must NOT blindly assume India-eligible if unconfirmed
    a3 = analyze_location_and_remote("Remote - Worldwide")
    assert a3.remote_eligibility == RemoteEligibility.REMOTE_WORLDWIDE
    assert a3.india_eligible is None

    # US-only remote: must be marked NOT India-eligible
    a4 = analyze_location_and_remote("Remote - US Only")
    assert a4.remote_eligibility == RemoteEligibility.REMOTE_REGION
    assert a4.india_eligible is False

    # Unqualified "Remote" for non-Indian company: must remain unknown/unconfirmed
    a5 = analyze_location_and_remote("Remote", company_country="US")
    assert a5.india_eligible is None

    # Gandhinagar / GIFT City
    a6 = analyze_location_and_remote("GIFT City, Gandhinagar")
    assert a6.city == "Gandhinagar"
    assert a6.state == "Gujarat"
    assert a6.india_eligible is True


def test_experience_and_seniority_flags() -> None:
    flag1, _ = evaluate_seniority("Junior Backend Engineer", 0, 2)
    assert flag1 == "entry_match"

    flag2, _ = evaluate_seniority("Senior Staff Engineer", 6, 10)
    assert flag2 == "seniority_mismatch"

    flag3, _ = evaluate_seniority("Software Engineer", None, None)
    assert flag3 == "neutral"


def test_cross_source_deduplication_and_no_false_merges(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "dedupe.db")
    conn = open_connection(db_path)
    try:
        repo = JobRepository(conn)
        scan_id = repo.create_scan_run(trigger_type="manual", ist_date="2026-12-04", status="running")

        j_gh = normalize_job(
            NormalizedJob(
                external_id="gh-101",
                source="greenhouse",
                company="Razorpay Software Pvt Ltd",
                title="Software Development Engineer - Backend",
                location="Bengaluru, India",
                description_html="<p>Build payment APIs with Go and Kafka.</p>",
                application_url="https://boards.greenhouse.io/razorpay/jobs/101?utm_source=linkedin",
            )
        )
        j_rss_same = normalize_job(
            NormalizedJob(
                external_id="rss-999",
                source="rss",
                company="Razorpay",
                title="Software Development Engineer - Backend",
                location="Bangalore, Karnataka",
                description_html="<p>Build payment APIs with Go and Kafka.</p>",
                application_url="https://razorpay.com/jobs/101",
            )
        )
        # Same title & company, DIFFERENT city -> must NOT falsely merge!
        j_different_city = normalize_job(
            NormalizedJob(
                external_id="gh-102",
                source="greenhouse",
                company="Razorpay Software Pvt Ltd",
                title="Software Development Engineer - Backend",
                location="Mumbai, India",
                description_html="<p>Build payment APIs in Mumbai.</p>",
                application_url="https://boards.greenhouse.io/razorpay/jobs/102",
            )
        )

        id1, act1 = repo.upsert_job(j_gh, source_key="greenhouse:razorpay", scan_id=scan_id)
        id2, act2 = repo.upsert_job(j_rss_same, source_key="rss:feed", scan_id=scan_id)
        id3, act3 = repo.upsert_job(j_different_city, source_key="greenhouse:razorpay", scan_id=scan_id)

        assert act1 == "NEW"
        assert id2 == id1  # Merged across sources!
        assert act2 == "EXISTING"
        assert id3 != id1  # Distinct city NOT falsely merged!

        detail = repo.get_job_detail(id1)
        assert detail is not None
        assert len(detail["sources"]) == 2
        urls = {s["application_url"] for s in detail["sources"]}
        assert "https://razorpay.com/jobs/101" in urls
    finally:
        conn.close()
