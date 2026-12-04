"""India location parsing, remote eligibility classification, and seniority flags."""

from __future__ import annotations

import re
from dataclasses import dataclass

from job_radar.models.job import RemoteEligibility

# Canonical Indian city -> (canonical_city, state)
INDIAN_CITIES: dict[str, tuple[str, str]] = {
    "bengaluru": ("Bengaluru", "Karnataka"),
    "bangalore": ("Bengaluru", "Karnataka"),
    "blr": ("Bengaluru", "Karnataka"),
    "hyderabad": ("Hyderabad", "Telangana"),
    "hyd": ("Hyderabad", "Telangana"),
    "pune": ("Pune", "Maharashtra"),
    "mumbai": ("Mumbai", "Maharashtra"),
    "bombay": ("Mumbai", "Maharashtra"),
    "navi mumbai": ("Mumbai", "Maharashtra"),
    "thane": ("Mumbai", "Maharashtra"),
    "chennai": ("Chennai", "Tamil Nadu"),
    "madras": ("Chennai", "Tamil Nadu"),
    "gurugram": ("Gurugram", "Haryana"),
    "gurgaon": ("Gurugram", "Haryana"),
    "noida": ("Noida", "Uttar Pradesh"),
    "greater noida": ("Noida", "Uttar Pradesh"),
    "delhi ncr": ("Delhi NCR", "Delhi NCR"),
    "ncr": ("Delhi NCR", "Delhi NCR"),
    "new delhi": ("Delhi NCR", "Delhi"),
    "delhi": ("Delhi NCR", "Delhi"),
    "faridabad": ("Delhi NCR", "Haryana"),
    "ghaziabad": ("Delhi NCR", "Uttar Pradesh"),
    "ahmedabad": ("Ahmedabad", "Gujarat"),
    "gandhinagar": ("Gandhinagar", "Gujarat"),
    "gift city": ("Gandhinagar", "Gujarat"),
    "surat": ("Surat", "Gujarat"),
    "vadodara": ("Vadodara", "Gujarat"),
    "kolkata": ("Kolkata", "West Bengal"),
    "calcutta": ("Kolkata", "West Bengal"),
    "jaipur": ("Jaipur", "Rajasthan"),
    "kochi": ("Kochi", "Kerala"),
    "cochin": ("Kochi", "Kerala"),
    "thiruvananthapuram": ("Thiruvananthapuram", "Kerala"),
    "trivandrum": ("Thiruvananthapuram", "Kerala"),
    "indore": ("Indore", "Madhya Pradesh"),
    "chandigarh": ("Chandigarh", "Chandigarh"),
    "mohali": ("Mohali", "Punjab"),
    "coimbatore": ("Coimbatore", "Tamil Nadu"),
    "nagpur": ("Nagpur", "Maharashtra"),
    "visakhapatnam": ("Visakhapatnam", "Andhra Pradesh"),
    "vizag": ("Visakhapatnam", "Andhra Pradesh"),
    "bhubaneswar": ("Bhubaneswar", "Odisha"),
    "mysuru": ("Mysuru", "Karnataka"),
    "mysore": ("Mysuru", "Karnataka"),
    "lucknow": ("Lucknow", "Uttar Pradesh"),
    "patna": ("Patna", "Bihar"),
    "guwahati": ("Guwahati", "Assam"),
}

_INDIAN_STATES: dict[str, str] = {
    "karnataka": "Karnataka",
    "maharashtra": "Maharashtra",
    "telangana": "Telangana",
    "tamil nadu": "Tamil Nadu",
    "gujarat": "Gujarat",
    "haryana": "Haryana",
    "uttar pradesh": "Uttar Pradesh",
    "west bengal": "West Bengal",
    "rajasthan": "Rajasthan",
    "kerala": "Kerala",
    "madhya pradesh": "Madhya Pradesh",
    "punjab": "Punjab",
    "odisha": "Odisha",
    "andhra pradesh": "Andhra Pradesh",
    "bihar": "Bihar",
    "assam": "Assam",
}

_NON_INDIA_REGIONS = (
    "united states",
    "usa",
    "u.s.",
    "us only",
    "us-only",
    "north america",
    "canada",
    "uk",
    "united kingdom",
    "london",
    "europe",
    "eu only",
    "emea",
    "latam",
    "latin america",
    "germany",
    "berlin",
    "france",
    "paris",
    "singapore",
    "australia",
    "sydney",
    "melbourne",
    "japan",
    "tokyo",
    "dubai",
    "uae",
    "saudi",
    "ireland",
    "dublin",
    "netherlands",
    "amsterdam",
    "spain",
    "poland",
    "brazil",
    "mexico",
    "israel",
    "tel aviv",
    "new york",
    "san francisco",
    "seattle",
    "austin",
    "boston",
    "chicago",
    "bay area",
    "toronto",
)

_CITY_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)", re.IGNORECASE), canonical, state)
    for alias, (canonical, state) in sorted(INDIAN_CITIES.items(), key=lambda kv: -len(kv[0]))
]

_STATE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)", re.IGNORECASE), state)
    for alias, state in sorted(_INDIAN_STATES.items(), key=lambda kv: -len(kv[0]))
]

_INDIA_WORD_RE = re.compile(r"(?<!\w)(india|bharat|pan[- ]india)(?!\w)", re.IGNORECASE)
_REMOTE_RE = re.compile(r"(?<!\w)(remote|work from home|wfh|telecommute|distributed)(?!\w)", re.IGNORECASE)
_HYBRID_RE = re.compile(r"(?<!\w)hybrid(?!\w)", re.IGNORECASE)
_ONSITE_RE = re.compile(r"(?<!\w)(on-?site|in-?office|in person)(?!\w)", re.IGNORECASE)
_WORLDWIDE_RE = re.compile(
    r"(?<!\w)(worldwide|anywhere|global|globally|work from anywhere|all countries)(?!\w)",
    re.IGNORECASE,
)
_INDIA_REMOTE_LOC_RE = re.compile(
    r"(remote\s*[-–/]\s*india|india\s*\(?remote\)?|remote\s+(?:in|within|across|from)\s+india|anywhere\s+in\s+india|wfh\s+india)",
    re.IGNORECASE,
)
_INDIA_WORK_ELIGIBILITY_DESC_RE = re.compile(
    r"(?:"
    r"remote\s*[-–/]\s*india"
    r"|remote\s+(?:in|within|across|from)\s+india"
    r"|anywhere\s+in\s+india"
    r"|wfh\s+(?:in\s+)?india"
    r"|(?:open|available|eligible|hiring|accepting\s+applications|authorized\s+to\s+work|based)\s+(?:to\s+(?:candidates|applicants)\s+)?(?:in|within|from)\s+india"
    r"|including\s+india\b"
    r"|india\s+(?:eligible|remote)"
    r"|(?:eligible\s+countries|work\s+location|location\s+requirements?)\s*:\s*[^\n.]*\bindia\b"
    r")",
    re.IGNORECASE,
)
_FOREIGN_ONLY_REMOTE_RE = re.compile(
    r"(?:"
    r"(?:us|usa|u\.s\.|united\s+states|uk|united\s+kingdom|eu|europe|emea|americas|north\s+america|latam|canada|australia)\s*(?:only|based|remote)"
    r"|remote\s*[-–(/]\s*(?:us|usa|u\.s\.|uk|eu|europe|emea|americas|north\s+america|latam|canada|australia|apac\s+excluding\s+india)\b"
    r"|(?:must|should|required\s+to)\s+(?:be\s+)?(?:located|based|residing|authorized\s+to\s+work)\s+in\s+(?:the\s+)?(?:us|usa|u\.s\.|united\s+states|uk|united\s+kingdom|eu|europe|canada|australia)\b"
    r")",
    re.IGNORECASE,
)
_APAC_RE = re.compile(r"(?<!\w)(apac|asia[- ]pacific|south asia)(?!\w)", re.IGNORECASE)


@dataclass(frozen=True)
class LocationAnalysis:
    city: str | None
    state: str | None
    country: str | None
    is_remote: bool | None
    remote_eligibility: RemoteEligibility
    india_eligible: bool | None
    india_eligibility_reason: str


def analyze_location_and_remote(
    location: str | None,
    description_text: str | None = None,
    *,
    is_remote_hint: bool | None = None,
    company_country: str | None = None,  # Retained for caller compatibility; never sets eligibility
) -> LocationAnalysis:
    """Classify Indian city/state, remote eligibility, and India eligibility without unsupported inference."""
    _ = company_country
    loc = (location or "").strip()
    desc_snippet = (description_text or "")[:3000]
    loc_lower = loc.lower()

    city: str | None = None
    state: str | None = None
    country: str | None = None

    for pat, canonical_city, st in _CITY_PATTERNS:
        if pat.search(loc):
            city = canonical_city
            state = st
            country = "IN"
            break

    if state is None:
        for pat, st in _STATE_PATTERNS:
            if pat.search(loc):
                state = st
                country = "IN"
                break

    has_india_in_loc = bool(_INDIA_WORD_RE.search(loc)) or country == "IN"
    if has_india_in_loc:
        country = "IN"

    foreign_loc_hits = [
        region
        for region in _NON_INDIA_REGIONS
        if re.search(rf"(?<!\w){re.escape(region)}(?!\w)", loc_lower)
    ]

    is_hybrid = bool(_HYBRID_RE.search(loc))
    is_onsite = bool(_ONSITE_RE.search(loc))
    is_remote_loc = bool(_REMOTE_RE.search(loc)) or (is_remote_hint is True)
    is_worldwide = bool(_WORLDWIDE_RE.search(loc))
    is_india_remote_loc = bool(_INDIA_REMOTE_LOC_RE.search(loc))
    has_explicit_india_eligibility_in_desc = bool(_INDIA_WORK_ELIGIBILITY_DESC_RE.search(desc_snippet))
    is_foreign_only = bool(_FOREIGN_ONLY_REMOTE_RE.search(loc)) or bool(
        _FOREIGN_ONLY_REMOTE_RE.search(desc_snippet)
    )

    # 1. Explicit India / Indian city in posting location
    if has_india_in_loc:
        if is_india_remote_loc or (is_remote_loc and not is_hybrid and not is_onsite):
            return LocationAnalysis(
                city=city,
                state=state,
                country="IN",
                is_remote=True,
                remote_eligibility=RemoteEligibility.REMOTE_INDIA,
                india_eligible=True,
                india_eligibility_reason="Confirmed: remote role explicitly eligible in India",
            )
        if is_hybrid:
            return LocationAnalysis(
                city=city,
                state=state,
                country="IN",
                is_remote=False,
                remote_eligibility=RemoteEligibility.HYBRID,
                india_eligible=True,
                india_eligibility_reason=f"Confirmed: hybrid role in {city or state or 'India'}",
            )
        if is_onsite or city or state:
            return LocationAnalysis(
                city=city,
                state=state,
                country="IN",
                is_remote=False if is_remote_hint is None else is_remote_hint,
                remote_eligibility=RemoteEligibility.ON_SITE,
                india_eligible=True,
                india_eligibility_reason=f"Confirmed: location in {city or state or 'India'}",
            )
        return LocationAnalysis(
            city=city,
            state=state,
            country="IN",
            is_remote=is_remote_hint,
            remote_eligibility=RemoteEligibility.UNKNOWN,
            india_eligible=True,
            india_eligibility_reason="Confirmed: India explicitly named in location",
        )

    # 2. Explicit foreign-only restrictions (even if worldwide is also claimed)
    if is_foreign_only:
        return LocationAnalysis(
            city=None,
            state=None,
            country=None,
            is_remote=True if is_remote_loc else (False if is_onsite else None),
            remote_eligibility=RemoteEligibility.REMOTE_REGION,
            india_eligible=False,
            india_eligibility_reason="Not eligible: restricted to non-India country or region",
        )

    # 3. Non-India physical/regional location (e.g. "London, UK", "San Francisco, CA")
    if foreign_loc_hits and not is_worldwide:
        return LocationAnalysis(
            city=None,
            state=None,
            country=None,
            is_remote=is_remote_loc if is_remote_loc else (False if is_onsite else None),
            remote_eligibility=(
                RemoteEligibility.REMOTE_REGION if is_remote_loc else RemoteEligibility.ON_SITE
            ),
            india_eligible=False,
            india_eligibility_reason=f"Not eligible: non-India location ({foreign_loc_hits[0]})",
        )

    # 4. Worldwide / global remote
    if is_worldwide:
        if has_explicit_india_eligibility_in_desc:
            return LocationAnalysis(
                city=None,
                state=None,
                country=None,
                is_remote=True,
                remote_eligibility=RemoteEligibility.REMOTE_WORLDWIDE,
                india_eligible=True,
                india_eligibility_reason="Confirmed: worldwide remote explicitly permitting India",
            )
        return LocationAnalysis(
            city=None,
            state=None,
            country=None,
            is_remote=True,
            remote_eligibility=RemoteEligibility.REMOTE_WORLDWIDE,
            india_eligible=None,
            india_eligibility_reason="Unconfirmed: worldwide remote listed without explicit India eligibility",
        )

    # 5. APAC / South Asia remote
    if _APAC_RE.search(loc) and is_remote_loc:
        if has_explicit_india_eligibility_in_desc:
            return LocationAnalysis(
                city=None,
                state=None,
                country=None,
                is_remote=True,
                remote_eligibility=RemoteEligibility.REMOTE_REGION,
                india_eligible=True,
                india_eligibility_reason="Confirmed: APAC remote role explicitly permitting India",
            )
        return LocationAnalysis(
            city=None,
            state=None,
            country=None,
            is_remote=True,
            remote_eligibility=RemoteEligibility.REMOTE_REGION,
            india_eligible=None,
            india_eligibility_reason="Unconfirmed: APAC remote listed without explicit India eligibility",
        )

    # 6. Unqualified remote ("Remote") -> only confirmed if posting text explicitly establishes India remote eligibility
    if is_remote_loc:
        if has_explicit_india_eligibility_in_desc:
            return LocationAnalysis(
                city=None,
                state=None,
                country="IN",
                is_remote=True,
                remote_eligibility=RemoteEligibility.REMOTE_INDIA,
                india_eligible=True,
                india_eligibility_reason="Confirmed: posting description explicitly permits remote work from India",
            )
        return LocationAnalysis(
            city=None,
            state=None,
            country=None,
            is_remote=True,
            remote_eligibility=RemoteEligibility.UNKNOWN,
            india_eligible=None,
            india_eligibility_reason="Unconfirmed: remote listed with no eligible country stated",
        )

    # 7. Missing or ambiguous location -> check explicit posting evidence only (never company HQ)
    if has_explicit_india_eligibility_in_desc:
        return LocationAnalysis(
            city=None,
            state=None,
            country="IN",
            is_remote=is_remote_hint,
            remote_eligibility=RemoteEligibility.UNKNOWN,
            india_eligible=True,
            india_eligibility_reason="Confirmed: posting description explicitly states India work eligibility",
        )

    return LocationAnalysis(
        city=None,
        state=None,
        country=None,
        is_remote=is_remote_hint,
        remote_eligibility=RemoteEligibility.UNKNOWN,
        india_eligible=None,
        india_eligibility_reason=(
            "Unconfirmed: missing location information"
            if not loc
            else "Unconfirmed: location unclear and India eligibility not stated"
        ),
    )


_SENIOR_TITLE_RE = re.compile(
    r"(?<!\w)(senior|sr\.?|staff|principal|lead|manager|director|vp|head of|architect|distinguished|iii|iv|l5|l6|sde[- ]?3|sde[- ]?iii)(?!\w)",
    re.IGNORECASE,
)
_ENTRY_TITLE_RE = re.compile(
    r"(?<!\w)(intern|internship|fresher|graduate|new grad|entry[- ]level|junior|jr\.?|associate|trainee|apprentice|sde[- ]?1|sde[- ]?i|l3)(?!\w)",
    re.IGNORECASE,
)


def evaluate_seniority(
    title: str,
    experience_min: float | None,
    experience_max: float | None,
    *,
    target_min: float = 0.0,
    target_max: float = 3.0,
) -> tuple[str, str]:
    """Return (seniority_flag, explanation) without discarding opportunities."""
    if experience_min is not None and experience_min > target_max:
        return (
            "seniority_mismatch",
            f"Requires {experience_min:g}+ years of experience (target {target_min:g}–{target_max:g} yrs)",
        )
    if _SENIOR_TITLE_RE.search(title):
        if experience_min is not None and experience_min <= target_max:
            return ("borderline", f"Senior title ({title}) with {experience_min:g}+ yrs stated")
        return ("seniority_mismatch", "Senior/Lead/Staff title; likely above 0–3 years experience")
    if _ENTRY_TITLE_RE.search(title):
        return ("entry_match", "Entry-level / Junior / Associate / Intern / Graduate role")
    if experience_min is not None and experience_min <= target_max:
        return ("entry_match", f"Experience requirement ({experience_min:g}–{(experience_max or experience_min):g} yrs) fits 0–3 years")
    return ("neutral", "Experience requirement not explicitly stated")
