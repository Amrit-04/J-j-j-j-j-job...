"""Cross-source deduplication helpers avoiding false merges."""

from __future__ import annotations

import hashlib
import re

from job_radar.models.job import NormalizedJob

_CORP_SUFFIX_RE = re.compile(
    r"\b(?:(?:software|systems|solutions|services)\s+(?=(?:pvt|private|ltd|limited|inc|llc|corp))|inc\.?|llc|ltd\.?|limited|pvt\.?|private|corp\.?|corporation|technologies|technology|labs|india)\b",
    re.IGNORECASE,
)


def normalize_company_name(name: str) -> str:
    cleaned = _CORP_SUFFIX_RE.sub("", name.lower())
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned).strip()
    return cleaned or re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def normalize_job_title(title: str) -> str:
    cleaned = re.sub(r"\([^)]*\)", " ", title.lower())
    cleaned = re.sub(r"[^a-z0-9+.#]+", " ", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned)


def locations_compatible(
    city_a: str | None,
    country_a: str | None,
    loc_a: str | None,
    city_b: str | None,
    country_b: str | None,
    loc_b: str | None,
) -> bool:
    """Return True if two locations can reasonably refer to the same job posting."""
    if country_a and country_b and country_a.upper() != country_b.upper():
        return False
    if city_a and city_b:
        return city_a.strip().lower() == city_b.strip().lower()
    if ((city_a and not city_b) or (city_b and not city_a)) and loc_a and loc_b:
        # If one names a specific city and the other names a completely different non-empty location string
        la, lb = loc_a.lower(), loc_b.lower()
        if (city_a and city_a.lower() not in lb and "remote" not in lb and lb.strip() != "india") or (
            city_b and city_b.lower() not in la and "remote" not in la and la.strip() != "india"
        ):
            return False
    if loc_a and loc_b and not city_a and not city_b:
        na = re.sub(r"[^a-z0-9]+", " ", loc_a.lower()).strip()
        nb = re.sub(r"[^a-z0-9]+", " ", loc_b.lower()).strip()
        if na and nb and na != nb and na not in nb and nb not in na:
            return False
    return True


def build_canonical_key(job: NormalizedJob) -> str:
    """Create a deterministic unique canonical_key for a new canonical job row."""
    if job.canonical_url:
        digest = hashlib.sha256(job.canonical_url.encode("utf-8")).hexdigest()[:24]
        return f"url:{digest}"
    norm_co = normalize_company_name(job.company)
    norm_title = normalize_job_title(job.title)
    loc_part = (job.city or job.location or job.country or "unknown").strip().lower()
    raw = f"{job.source}|{job.external_id}|{norm_co}|{norm_title}|{loc_part}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"job:{digest}"
