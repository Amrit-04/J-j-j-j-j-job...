"""Tests for deterministic relevance ranking, profile classification, and missing-info rules."""

from __future__ import annotations

from job_radar.config import load_profiles
from job_radar.models.job import NormalizedJob, ScoreTier
from job_radar.normalizers import normalize_job
from job_radar.scoring import score_and_classify_job


def test_scoring_ranks_matching_profiles_accurately() -> None:
    profiles = load_profiles()

    sde_job = normalize_job(
        NormalizedJob(
            external_id="1",
            source="greenhouse",
            company="Groww",
            title="Backend Engineer (0-2 years)",
            location="Bengaluru, India",
            description_text=(
                "Build low latency distributed systems and backend REST APIs using Go, C++, "
                "Python, PostgreSQL, Redis, Kafka, and Docker on Linux. Strong data structures "
                "and system design fundamentals required. 0-2 years experience."
            ),
        )
    )
    aiml_job = normalize_job(
        NormalizedJob(
            external_id="2",
            source="ashby",
            company="Sarvam AI",
            title="Generative AI Engineer",
            location="Remote - India",
            description_text=(
                "Develop agentic AI and multi-agent systems with Python, PyTorch, LLM, RAG, "
                "LangChain, LangGraph, Hugging Face Transformers, Qdrant vector databases, "
                "and CUDA model serving inference pipelines. 1-3 years experience."
            ),
        )
    )
    ds_job = normalize_job(
        NormalizedJob(
            external_id="3",
            source="greenhouse",
            company="IMC Trading",
            title="Quantitative Researcher",
            location="Mumbai, India",
            description_text=(
                "Perform statistical modelling, time series forecasting, hypothesis testing, "
                "feature engineering, A/B testing, and predictive data analysis using Python, SQL, "
                "Pandas, NumPy, and Scikit-learn. 0-2 years experience."
            ),
        )
    )

    s_sde = score_and_classify_job(sde_job, profiles)
    s_aiml = score_and_classify_job(aiml_job, profiles)
    s_ds = score_and_classify_job(ds_job, profiles)

    assert "sde" in s_sde.categories
    assert s_sde.profile_scores["sde"].total_score >= 80.0
    assert s_sde.profile_scores["sde"].tier == ScoreTier.EXCELLENT
    assert any("Kafka" in r or "Go" in r or "PostgreSQL" in r for r in s_sde.profile_scores["sde"].reasons)

    assert "aiml" in s_aiml.categories
    assert s_aiml.profile_scores["aiml"].total_score >= 80.0
    assert s_aiml.profile_scores["aiml"].total_score > s_aiml.profile_scores["sde"].total_score

    assert "datascience" in s_ds.categories
    assert s_ds.profile_scores["datascience"].total_score >= 80.0


def test_missing_information_never_counted_as_positive_signal() -> None:
    profiles = load_profiles()
    sparse = normalize_job(
        NormalizedJob(
            external_id="sparse-1",
            source="rss",
            company="Mystery Corp",
            title="Operations Coordinator",
            location=None,
            description_text=None,
        )
    )
    scored = score_and_classify_job(sparse, profiles)
    for pscore in scored.profile_scores.values():
        assert pscore.breakdown.description == 0.0
        assert pscore.breakdown.location_remote == 0.0
        assert pscore.breakdown.skills == 0.0
        assert pscore.total_score < 50.0
        assert pscore.tier == ScoreTier.LOW_PRIORITY
        assert any("missing" in r.lower() or "unclear" in r.lower() for r in pscore.reasons)
