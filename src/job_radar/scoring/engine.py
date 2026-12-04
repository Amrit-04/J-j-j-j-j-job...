"""Deterministic job relevance scoring and classification engine."""

from __future__ import annotations

import re

from job_radar.config import PreferencesConfig, ProfileDefinition, ProfilesConfig
from job_radar.filters.india import evaluate_seniority
from job_radar.models.job import (
    NormalizedJob,
    ProfileScore,
    RemoteEligibility,
    ScoreBreakdown,
    ScoreTier,
)


def tier_for_score(score: float) -> ScoreTier:
    if score >= 80.0:
        return ScoreTier.EXCELLENT
    if score >= 65.0:
        return ScoreTier.STRONG
    if score >= 50.0:
        return ScoreTier.POSSIBLE
    return ScoreTier.LOW_PRIORITY


def _keyword_matches(text: str, keyword: str) -> bool:
    if not text or not keyword:
        return False
    # Special handling for short "Go" to avoid matching English verb "go"
    if keyword.lower() == "go":
        return bool(
            re.search(
                r"(?<![a-z0-9_])Go(?:\s+(?:language|programming|developer|engineer|backend|services?|1\.\d+)|(?=/|\s*,|\s*\)))",
                text,
            )
            or re.search(r"(?<!\w)Golang(?!\w)", text, re.IGNORECASE)
        )
    escaped = re.escape(keyword)
    return bool(re.search(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", text, re.IGNORECASE))


def _score_title(
    title: str,
    profile: ProfileDefinition,
    reasons: list[str],
) -> float:
    title_clean = title.strip()
    if not title_clean:
        return 0.0

    for candidate in profile.titles.primary:
        if _keyword_matches(title_clean, candidate):
            reasons.append(f"Title matches {profile.display_name} ({candidate})")
            return 25.0

    for candidate in profile.titles.secondary:
        if _keyword_matches(title_clean, candidate):
            reasons.append(f"Title aligns with {profile.display_name} ({candidate})")
            return 18.0

    # Partial token overlap on title words (excluding generic words like engineer/developer)
    generic = {"engineer", "developer", "analyst", "scientist", "intern", "associate", "junior", "senior"}
    title_tokens = set(re.findall(r"[a-z0-9+]+", title_clean.lower())) - generic
    prof_tokens: set[str] = set()
    for t in profile.titles.primary + profile.titles.secondary:
        prof_tokens.update(set(re.findall(r"[a-z0-9+]+", t.lower())) - generic)
    overlap = title_tokens & prof_tokens
    if overlap:
        reasons.append(f"Title shares domain keywords ({', '.join(sorted(overlap))})")
        return min(12.0, 6.0 * len(overlap))

    return 0.0


def _score_skills(
    job: NormalizedJob,
    profile: ProfileDefinition,
    reasons: list[str],
) -> tuple[float, list[str]]:
    text = f"{job.title}\n{job.description_text or ''}"
    existing_lower = {s.lower() for s in job.skills}
    matched: list[str] = []
    seen_lower: set[str] = set()

    for kw in profile.keywords:
        kl = kw.lower()
        # Avoid double-counting Golang and Go as two separate skills
        canonical_key = "go" if kl == "golang" else kl
        if canonical_key in seen_lower:
            continue
        if kl in existing_lower or _keyword_matches(text, kw):
            seen_lower.add(canonical_key)
            matched.append(kw)

    if not matched:
        return 0.0, []

    # 6 strong keyword hits = full 30 points (5 pts each, capped at 30)
    points = min(30.0, round(len(matched) * 5.0, 2))
    sample = ", ".join(matched[:4])
    suffix = f" (+{len(matched) - 4} more)" if len(matched) > 4 else ""
    reasons.append(f"Mentions {sample}{suffix}")
    return points, matched


def _score_description(
    job: NormalizedJob,
    profile: ProfileDefinition,
    reasons: list[str],
) -> float:
    desc = (job.description_text or "").strip()
    if not desc:
        reasons.append("Job description missing; description relevance scored 0")
        return 0.0

    hits = [sig for sig in profile.description_signals if _keyword_matches(desc, sig)]
    if not hits:
        return 2.0  # Has description text, but no profile-specific signals

    # Up to 20 points: 4 points per signal up to 5 signals
    points = min(20.0, round(len(hits) * 4.0, 2))
    if len(hits) >= 2:
        reasons.append(f"Description highlights {', '.join(hits[:3])}")
    return points


def _score_location_remote(
    job: NormalizedJob,
    preferences: PreferencesConfig,
    reasons: list[str],
) -> float:
    if job.india_eligible is False:
        reasons.append(f"Not India-eligible ({job.india_eligibility_reason or 'non-India region'})")
        return 0.0

    preferred = {c.lower() for c in preferences.preferred_cities}
    city_lower = (job.city or "").lower()

    if job.remote_eligibility == RemoteEligibility.REMOTE_INDIA:
        reasons.append("Remote within India eligible")
        return 15.0

    if city_lower and city_lower in preferred:
        reasons.append(f"Location ({job.city}) is within preferred Indian region")
        return 15.0 if job.remote_eligibility != RemoteEligibility.ON_SITE else 14.0

    if job.india_eligible is True:
        if job.remote_eligibility == RemoteEligibility.HYBRID:
            reasons.append(f"Hybrid role in India ({job.city or job.location or 'India'})")
            return 12.0
        if job.city or job.country == "IN":
            reasons.append(f"India location ({job.city or job.location or 'India'})")
            return 11.0
        return 10.0

    if job.remote_eligibility == RemoteEligibility.REMOTE_WORLDWIDE:
        reasons.append("Worldwide remote listed; India eligibility not explicitly confirmed")
        return 8.0

    if job.remote_eligibility == RemoteEligibility.REMOTE_REGION:
        reasons.append("Regional remote eligibility; check India availability")
        return 5.0

    reasons.append("Location or remote eligibility is unclear")
    return 0.0


def _score_experience(
    job: NormalizedJob,
    preferences: PreferencesConfig,
    reasons: list[str],
) -> float:
    flag, detail = evaluate_seniority(
        job.title,
        job.experience_min,
        job.experience_max,
        target_min=preferences.target_experience_min,
        target_max=preferences.target_experience_max,
    )
    if flag == "entry_match":
        reasons.append(detail)
        return 10.0
    if flag == "borderline":
        reasons.append(detail)
        return 6.0
    if flag == "seniority_mismatch":
        reasons.append(detail)
        return 2.0
    # Missing experience information must NOT be counted as a strong positive signal
    reasons.append("Experience requirements not specified")
    return 4.0


def score_job_for_profile(
    job: NormalizedJob,
    profile: ProfileDefinition,
    preferences: PreferencesConfig,
) -> ProfileScore:
    """Deterministically score a NormalizedJob against one career profile (0-100)."""
    reasons: list[str] = []
    title_pts = _score_title(job.title, profile, reasons)
    skills_pts, matched_skills = _score_skills(job, profile, reasons)
    desc_pts = _score_description(job, profile, reasons)
    loc_pts = _score_location_remote(job, preferences, reasons)
    exp_pts = _score_experience(job, preferences, reasons)

    total = round(min(100.0, title_pts + skills_pts + desc_pts + loc_pts + exp_pts), 1)
    breakdown = ScoreBreakdown(
        title=title_pts,
        skills=skills_pts,
        description=desc_pts,
        location_remote=loc_pts,
        experience=exp_pts,
    )
    return ProfileScore(
        profile_id=profile.id,
        profile_name=profile.display_name,
        total_score=total,
        tier=tier_for_score(total),
        breakdown=breakdown,
        reasons=reasons,
        matched_skills=matched_skills,
    )


def score_and_classify_job(job: NormalizedJob, profiles_cfg: ProfilesConfig) -> NormalizedJob:
    """Score a job against all configured profiles and assign matching professional categories."""
    scores: dict[str, ProfileScore] = {}
    for pid, pdef in profiles_cfg.profiles.items():
        scores[pid] = score_job_for_profile(job, pdef, profiles_cfg.preferences)

    # Classify into categories where profile score >= 50 (Possible+) OR title/skills strongly matched
    ranked = sorted(scores.values(), key=lambda s: s.total_score, reverse=True)
    categories = [
        s.profile_id
        for s in ranked
        if s.total_score >= 50.0 or (s.breakdown.title >= 18.0 and s.total_score >= 40.0)
    ]

    return job.model_copy(
        update={
            "profile_scores": scores,
            "categories": categories,
        }
    )
