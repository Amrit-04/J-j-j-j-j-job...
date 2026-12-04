"""Job normalization and field extraction."""

from __future__ import annotations

import hashlib
import re

from job_radar.filters.india import analyze_location_and_remote, evaluate_seniority
from job_radar.models.job import NormalizedJob
from job_radar.security.html_sanitizer import html_to_plain_text, sanitize_html
from job_radar.security.url_safety import canonicalize_url

# Ordered longest/most specific first so substring artifacts don't dominate
_SKILL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("C++", re.compile(r"(?<![A-Za-z0-9_])C\+\+(?![A-Za-z0-9_])", re.IGNORECASE)),
    ("C#", re.compile(r"(?<![A-Za-z0-9_])C#(?![A-Za-z0-9_])", re.IGNORECASE)),
    ("Python", re.compile(r"(?<!\w)Python(?!\w)", re.IGNORECASE)),
    ("Golang", re.compile(r"(?<!\w)Golang(?!\w)", re.IGNORECASE)),
    ("Go", re.compile(r"(?<![a-z0-9_])Go(?:\s+(?:language|programming|developer|engineer|backend|services?|1\.\d+)|(?=/|\s*,|\s*\)))")),
    ("Rust", re.compile(r"(?<!\w)Rust(?!\w)", re.IGNORECASE)),
    ("Java", re.compile(r"(?<!\w)Java(?!\w)", re.IGNORECASE)),
    ("TypeScript", re.compile(r"(?<!\w)TypeScript(?!\w)", re.IGNORECASE)),
    ("JavaScript", re.compile(r"(?<!\w)JavaScript(?!\w)", re.IGNORECASE)),
    ("SQL", re.compile(r"(?<!\w)SQL(?!\w)", re.IGNORECASE)),
    ("PostgreSQL", re.compile(r"(?<!\w)(?:PostgreSQL|Postgres)(?!\w)", re.IGNORECASE)),
    ("MySQL", re.compile(r"(?<!\w)MySQL(?!\w)", re.IGNORECASE)),
    ("SQLite", re.compile(r"(?<!\w)SQLite(?!\w)", re.IGNORECASE)),
    ("Redis", re.compile(r"(?<!\w)Redis(?!\w)", re.IGNORECASE)),
    ("Kafka", re.compile(r"(?<!\w)(?:Apache\s+)?Kafka(?!\w)", re.IGNORECASE)),
    ("RabbitMQ", re.compile(r"(?<!\w)RabbitMQ(?!\w)", re.IGNORECASE)),
    ("Docker", re.compile(r"(?<!\w)Docker(?!\w)", re.IGNORECASE)),
    ("Kubernetes", re.compile(r"(?<!\w)(?:Kubernetes|K8s)(?!\w)", re.IGNORECASE)),
    ("Linux", re.compile(r"(?<!\w)Linux(?!\w)", re.IGNORECASE)),
    ("gRPC", re.compile(r"(?<!\w)gRPC(?!\w)", re.IGNORECASE)),
    ("REST APIs", re.compile(r"(?<!\w)REST(?:ful)?\s*APIs?(?!\w)", re.IGNORECASE)),
    ("GraphQL", re.compile(r"(?<!\w)GraphQL(?!\w)", re.IGNORECASE)),
    ("Distributed Systems", re.compile(r"(?<!\w)Distributed\s+Systems(?!\w)", re.IGNORECASE)),
    ("System Design", re.compile(r"(?<!\w)System\s+Design(?!\w)", re.IGNORECASE)),
    ("Microservices", re.compile(r"(?<!\w)Microservices(?!\w)", re.IGNORECASE)),
    ("Concurrency", re.compile(r"(?<!\w)Concurren(?:cy|t)(?!\w)", re.IGNORECASE)),
    ("Operating Systems", re.compile(r"(?<!\w)Operating\s+Systems(?!\w)", re.IGNORECASE)),
    ("Data Structures", re.compile(r"(?<!\w)Data\s+Structures(?!\w)", re.IGNORECASE)),
    ("Algorithms", re.compile(r"(?<!\w)Algorithms?(?!\w)", re.IGNORECASE)),
    ("PyTorch", re.compile(r"(?<!\w)PyTorch(?!\w)", re.IGNORECASE)),
    ("TensorFlow", re.compile(r"(?<!\w)TensorFlow(?!\w)", re.IGNORECASE)),
    ("LLM", re.compile(r"(?<!\w)LLMs?(?!\w)", re.IGNORECASE)),
    ("RAG", re.compile(r"(?<!\w)RAG(?!\w)")),
    ("LangChain", re.compile(r"(?<!\w)LangChain(?!\w)", re.IGNORECASE)),
    ("LangGraph", re.compile(r"(?<!\w)LangGraph(?!\w)", re.IGNORECASE)),
    ("LlamaIndex", re.compile(r"(?<!\w)LlamaIndex(?!\w)", re.IGNORECASE)),
    ("Hugging Face", re.compile(r"(?<!\w)Hugging\s*Face(?!\w)", re.IGNORECASE)),
    ("Transformers", re.compile(r"(?<!\w)Transformers(?!\w)", re.IGNORECASE)),
    ("Embeddings", re.compile(r"(?<!\w)Embeddings?(?!\w)", re.IGNORECASE)),
    ("Vector Databases", re.compile(r"(?<!\w)Vector\s+Databases?(?!\w)", re.IGNORECASE)),
    ("FAISS", re.compile(r"(?<!\w)FAISS(?!\w)", re.IGNORECASE)),
    ("ChromaDB", re.compile(r"(?<!\w)Chroma(?:DB)?(?!\w)", re.IGNORECASE)),
    ("Qdrant", re.compile(r"(?<!\w)Qdrant(?!\w)", re.IGNORECASE)),
    ("Agentic AI", re.compile(r"(?<!\w)Agentic\s+AI(?!\w)", re.IGNORECASE)),
    ("Multi-Agent Systems", re.compile(r"(?<!\w)Multi[- ]Agent(?:\s+Systems)?(?!\w)", re.IGNORECASE)),
    ("ONNX Runtime", re.compile(r"(?<!\w)ONNX(?:\s+Runtime)?(?!\w)", re.IGNORECASE)),
    ("MLOps", re.compile(r"(?<!\w)MLOps(?!\w)", re.IGNORECASE)),
    ("CUDA", re.compile(r"(?<!\w)CUDA(?!\w)", re.IGNORECASE)),
    ("Model Serving", re.compile(r"(?<!\w)Model\s+Serving(?!\w)", re.IGNORECASE)),
    ("NLP", re.compile(r"(?<!\w)NLP(?!\w)")),
    ("Computer Vision", re.compile(r"(?<!\w)Computer\s+Vision(?!\w)", re.IGNORECASE)),
    ("Pandas", re.compile(r"(?<!\w)Pandas(?!\w)", re.IGNORECASE)),
    ("NumPy", re.compile(r"(?<!\w)NumPy(?!\w)", re.IGNORECASE)),
    ("Scikit-learn", re.compile(r"(?<!\w)Scikit[- ]learn(?!\w)", re.IGNORECASE)),
    ("Statistics", re.compile(r"(?<!\w)Statistics(?!\w)", re.IGNORECASE)),
    ("Probability", re.compile(r"(?<!\w)Probability(?!\w)", re.IGNORECASE)),
    ("Time Series", re.compile(r"(?<!\w)Time\s+Series(?!\w)", re.IGNORECASE)),
    ("Hypothesis Testing", re.compile(r"(?<!\w)Hypothesis\s+Testing(?!\w)", re.IGNORECASE)),
    ("Feature Engineering", re.compile(r"(?<!\w)Feature\s+Engineering(?!\w)", re.IGNORECASE)),
    ("A/B Testing", re.compile(r"(?<!\w)A/B\s+Testing(?!\w)", re.IGNORECASE)),
    ("Quantitative Modelling", re.compile(r"(?<!\w)Quantitative\s+Modell?ing(?!\w)", re.IGNORECASE)),
    ("Data Visualization", re.compile(r"(?<!\w)Data\s+Visualization(?!\w)", re.IGNORECASE)),
    ("FastAPI", re.compile(r"(?<!\w)FastAPI(?!\w)", re.IGNORECASE)),
    ("AWS", re.compile(r"(?<!\w)AWS(?!\w)")),
    ("GCP", re.compile(r"(?<!\w)GCP(?!\w)")),
    ("Spark", re.compile(r"(?<!\w)(?:Apache\s+)?Spark(?!\w)", re.IGNORECASE)),
]

_EXP_RANGE_RE = re.compile(
    r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_EXP_MIN_RE = re.compile(
    r"(?:minimum\s+of\s+|at\s+least\s+|min\.?\s*)?(\d{1,2})\s*\+\s*(?:years?|yrs?)\s+(?:of\s+)?(?:experience|relevant|software|engineering|industry)?",
    re.IGNORECASE,
)
_EXP_PLAIN_RE = re.compile(
    r"(?:experience\s*(?:of|:)?\s*)(\d{1,2})\s*(?:years?|yrs?)",
    re.IGNORECASE,
)


def extract_experience_years(title: str, description_text: str | None) -> tuple[float | None, float | None]:
    """Extract explicitly stated years of experience, or (None, None) when unstated."""
    text = f"{title}\n{description_text or ''}"
    m = _EXP_RANGE_RE.search(text)
    if m:
        low, high = float(m.group(1)), float(m.group(2))
        if 0 <= low <= high <= 25:
            return low, high
    m = _EXP_MIN_RE.search(text)
    if m:
        low = float(m.group(1))
        if 0 <= low <= 25:
            return low, None
    m = _EXP_PLAIN_RE.search(text)
    if m:
        low = float(m.group(1))
        if 0 <= low <= 25:
            return low, None
    if re.search(r"(?<!\w)(fresher|new grad|graduate trainee)(?!\w)", text, re.IGNORECASE):
        return 0.0, 1.0
    return None, None


def extract_skills(title: str, description_text: str | None, existing: list[str] | None = None) -> list[str]:
    """Extract normalized skills from title and description without inventing missing skills."""
    text = f"{title}\n{description_text or ''}"
    seen: dict[str, str] = {}
    for s in existing or []:
        cleaned = s.strip()
        if cleaned:
            seen.setdefault(cleaned.lower(), cleaned)
    for canonical, pat in _SKILL_PATTERNS:
        if pat.search(text):
            key = canonical.lower()
            if key == "golang" and "go" in seen:
                continue
            seen.setdefault(key, canonical)
    return list(seen.values())


def compute_description_fingerprint(description_text: str | None) -> str | None:
    """Compute a stable SHA-256 fingerprint over whitespace-folded plain-text description."""
    if not description_text:
        return None
    folded = re.sub(r"\s+", " ", description_text).strip().lower()
    if not folded:
        return None
    return hashlib.sha256(folded.encode("utf-8")).hexdigest()


def normalize_employment_type(raw: str | None, title: str = "") -> str | None:
    """Normalize employment type only when explicitly indicated; otherwise return None."""
    combined = f"{raw or ''} {title}".strip().lower()
    if not combined:
        return None
    if raw:
        r = raw.strip().lower()
        if "intern" in r:
            return "internship"
        if "part" in r:
            return "part_time"
        if "contract" in r or "freelance" in r or "temp" in r:
            return "contract"
        if "full" in r or "permanent" in r or "regular" in r:
            return "full_time"
    if re.search(r"(?<!\w)intern(?:ship)?(?!\w)", title, re.IGNORECASE):
        return "internship"
    return None


def normalize_job(
    job: NormalizedJob,
    *,
    company_country: str | None = None,
    target_exp_min: float = 0.0,
    target_exp_max: float = 3.0,
) -> NormalizedJob:
    """Sanitize HTML, extract plain text, normalize URL/location/skills/experience."""
    clean_html = sanitize_html(job.description_html)
    plain_text = job.description_text.strip() if job.description_text else None
    if not plain_text and clean_html:
        plain_text = html_to_plain_text(clean_html)
    elif plain_text and "<" in plain_text and ">" in plain_text and not clean_html:
        clean_html = sanitize_html(plain_text)
        plain_text = html_to_plain_text(clean_html) or plain_text

    app_url = job.application_url or job.source_url
    canon_url = job.canonical_url or canonicalize_url(app_url) or canonicalize_url(job.source_url)

    loc_analysis = analyze_location_and_remote(
        job.location,
        plain_text,
        is_remote_hint=job.is_remote,
        company_country=company_country,
    )

    exp_min, exp_max = job.experience_min, job.experience_max
    if exp_min is None and exp_max is None:
        exp_min, exp_max = extract_experience_years(job.title, plain_text)

    emp_type = job.employment_type or normalize_employment_type(None, job.title)
    skills = extract_skills(job.title, plain_text, job.skills)
    fingerprint = compute_description_fingerprint(plain_text)
    seniority_flag, _ = evaluate_seniority(
        job.title,
        exp_min,
        exp_max,
        target_min=target_exp_min,
        target_max=target_exp_max,
    )

    return job.model_copy(
        update={
            "title": re.sub(r"\s+", " ", job.title).strip(),
            "company": re.sub(r"\s+", " ", job.company).strip(),
            "company_country": job.company_country or company_country,
            "canonical_url": canon_url,
            "description_html": clean_html,
            "description_text": plain_text,
            "description_fingerprint": fingerprint,
            "city": job.city or loc_analysis.city,
            "state": job.state or loc_analysis.state,
            "country": job.country or loc_analysis.country,
            "is_remote": job.is_remote if job.is_remote is not None else loc_analysis.is_remote,
            "remote_eligibility": (
                job.remote_eligibility
                if job.remote_eligibility != "unknown"
                else loc_analysis.remote_eligibility
            ),
            "employment_type": emp_type,
            "experience_min": exp_min,
            "experience_max": exp_max,
            "skills": skills,
            "india_eligible": (
                job.india_eligible if job.india_eligible is not None else loc_analysis.india_eligible
            ),
            "india_eligibility_reason": (
                job.india_eligibility_reason or loc_analysis.india_eligibility_reason
            ),
            "seniority_flag": seniority_flag,
        }
    )
