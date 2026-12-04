"""Schema.org JobPosting JSON-LD extractor with robots.txt compliance."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.adapters.http_client import HttpFetchError, SafeHttpClient
from job_radar.models.job import AdapterStatus, NormalizedJob
from job_radar.normalizers.job_normalizer import normalize_employment_type, normalize_job

_MAX_POSTINGS = 500


def _is_job_posting(record: dict[str, Any]) -> bool:
    t = record.get("@type")
    if t == "JobPosting":
        return True
    if isinstance(t, list):
        return "JobPosting" in t
    return bool(isinstance(t, str) and t.endswith(":JobPosting"))


def extract_job_postings_from_html(html: str) -> list[dict[str, Any]]:
    """Extract every Schema.org JobPosting from JSON-LD objects, arrays, @graph, and ItemList."""
    found: list[dict[str, Any]] = []

    def visit(data: Any, depth: int) -> None:
        if len(found) >= _MAX_POSTINGS or depth > 8 or data is None:
            return
        if isinstance(data, list):
            for entry in data:
                visit(entry, depth + 1)
            return
        if not isinstance(data, dict):
            return
        if _is_job_posting(data):
            found.append(data)
            return
        if "@graph" in data:
            visit(data["@graph"], depth + 1)
        if "itemListElement" in data:
            visit(data["itemListElement"], depth + 1)
        if "item" in data:
            visit(data["item"], depth + 1)

    soup = BeautifulSoup(html, "lxml")
    for script in soup.find_all("script", attrs={"type": lambda v: v and "ld+json" in v.lower()}):
        raw_text = script.string or script.get_text() or ""
        if not raw_text.strip():
            continue
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            continue
        visit(parsed, 0)
    return found


def _parse_dt(val: Any) -> dt.datetime | None:
    if not val or not isinstance(val, str):
        return None
    s = val.strip()
    try:
        parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    except ValueError:
        pass
    try:
        d = dt.date.fromisoformat(s[:10])
        return dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC)
    except ValueError:
        return None


def _extract_location(raw: dict[str, Any]) -> str | None:
    job_loc = raw.get("jobLocation")
    entries = job_loc if isinstance(job_loc, list) else ([job_loc] if job_loc else [])
    parts: list[str] = []
    for entry in entries:
        if isinstance(entry, str) and entry.strip():
            parts.append(entry.strip())
        elif isinstance(entry, dict):
            addr = entry.get("address")
            if isinstance(addr, str) and addr.strip():
                parts.append(addr.strip())
            elif isinstance(addr, dict):
                loc_bits = [
                    str(addr.get("addressLocality") or "").strip(),
                    str(addr.get("addressRegion") or "").strip(),
                    str(addr.get("addressCountry") or "").strip()
                    if not isinstance(addr.get("addressCountry"), dict)
                    else str(addr["addressCountry"].get("name") or "").strip(),
                ]
                joined = ", ".join(b for b in loc_bits if b)
                if joined:
                    parts.append(joined)
            elif entry.get("name"):
                parts.append(str(entry["name"]).strip())
    if not parts and raw.get("applicantLocationRequirements"):
        req = raw["applicantLocationRequirements"]
        reqs = req if isinstance(req, list) else [req]
        for r in reqs:
            if isinstance(r, dict) and r.get("name"):
                parts.append(str(r["name"]).strip())
    return "; ".join(dict.fromkeys(parts)) or None


def _extract_salary(raw: dict[str, Any]) -> tuple[float | None, float | None, str | None, str | None]:
    bs = raw.get("baseSalary")
    if not isinstance(bs, dict):
        return None, None, None, None
    currency = bs.get("currency")
    val = bs.get("value")
    sal_min: float | None = None
    sal_max: float | None = None
    period: str | None = None

    def _num(v: Any) -> float | None:
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            try:
                return float(v.replace(",", "").strip())
            except ValueError:
                return None
        return None

    if isinstance(val, dict):
        sal_min = _num(val.get("minValue")) or _num(val.get("value"))
        sal_max = _num(val.get("maxValue"))
        if val.get("unitText"):
            period = str(val["unitText"]).lower()
    else:
        sal_min = _num(bs.get("minValue")) or _num(val)
        sal_max = _num(bs.get("maxValue"))
        if bs.get("unitText"):
            period = str(bs["unitText"]).lower()

    return sal_min, sal_max, (str(currency).upper() if currency else None), period


class JsonLdAdapter(SourceAdapter):
    """Adapter for authorized career pages exposing schema.org JobPosting JSON-LD."""

    adapter_name = "jsonld"

    def __init__(
        self,
        *,
        page_url: str,
        company_name: str,
        http_client: SafeHttpClient,
        company_country: str | None = None,
        respect_robots: bool = True,
    ) -> None:
        super().__init__(source_key=f"jsonld:{page_url}")
        self.page_url = page_url
        self.company_name = company_name
        self.http_client = http_client
        self.company_country = company_country
        self.respect_robots = respect_robots

    async def _is_allowed_by_robots(self) -> bool:
        if not self.respect_robots:
            return True
        parsed = urlparse(self.page_url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        try:
            resp = await self.http_client.get_text(robots_url)
        except HttpFetchError as exc:
            # 404 on robots.txt means no disallow rules; 403/401 or network refusal should be treated cautiously
            return exc.status_code == 404
        except ValueError:
            return False

        rp = RobotFileParser()
        rp.parse(resp.text.splitlines())
        ua = self.http_client.config.user_agent.split("/")[0]
        return rp.can_fetch(ua, self.page_url) and rp.can_fetch("*", self.page_url)

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        title = str(raw.get("title") or raw.get("name") or "").strip()
        org = raw.get("hiringOrganization")
        company = self.company_name
        if isinstance(org, dict) and org.get("name"):
            company = str(org["name"]).strip()
        elif isinstance(org, str) and org.strip():
            company = org.strip()

        url = raw.get("url") or raw.get("sameAs") or self.page_url
        if isinstance(url, list):
            url = url[0] if url else self.page_url
        url_str = str(url).strip() if url else self.page_url

        ident = raw.get("identifier")
        ext_id = ""
        if isinstance(ident, dict) and ident.get("value"):
            ext_id = str(ident["value"]).strip()
        elif isinstance(ident, (str, int)):
            ext_id = str(ident).strip()
        if not ext_id:
            ext_id = hashlib.sha256(f"{company}|{title}|{url_str}".encode()).hexdigest()[:20]

        desc = raw.get("description")
        desc_html = str(desc) if isinstance(desc, str) and desc.strip() else None

        loc = _extract_location(raw)
        is_remote: bool | None = None
        if str(raw.get("jobLocationType") or "").upper() == "TELECOMMUTE":
            is_remote = True
            if not loc and raw.get("applicantLocationRequirements"):
                loc = f"Remote ({_extract_location({'applicantLocationRequirements': raw['applicantLocationRequirements']}) or ''})".strip()
            elif not loc:
                loc = "Remote"

        emp_raw = raw.get("employmentType")
        if isinstance(emp_raw, list):
            emp_raw = emp_raw[0] if emp_raw else None
        emp_type = normalize_employment_type(str(emp_raw) if emp_raw else None, title)

        sal_min, sal_max, sal_curr, sal_period = _extract_salary(raw)

        job = NormalizedJob(
            external_id=ext_id,
            source="jsonld",
            source_board=urlparse(self.page_url).netloc,
            source_url=self.page_url,
            company=company,
            title=title,
            description_html=desc_html,
            location=loc,
            is_remote=is_remote,
            employment_type=emp_type,
            salary_min=sal_min,
            salary_max=sal_max,
            salary_currency=sal_curr,
            salary_period=sal_period,
            posted_at=_parse_dt(raw.get("datePosted")),
            application_url=url_str,
            raw_metadata={"validThrough": raw.get("validThrough")},
        )
        return normalize_job(job, company_country=self.company_country)

    async def discover_jobs(
        self,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> DiscoveryResult:
        if not await self._is_allowed_by_robots():
            health = self._record_health(
                status=AdapterStatus.UNAVAILABLE,
                company=self.company_name,
                board_identifier=self.page_url,
                message="Disallowed by robots.txt",
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        try:
            resp = await self.http_client.get_text(
                self.page_url,
                etag=etag,
                last_modified=last_modified,
                expected_types=("text/html", "application/xhtml+xml"),
            )
        except (HttpFetchError, ValueError) as exc:
            health = self._record_health(
                status=AdapterStatus.UNAVAILABLE,
                company=self.company_name,
                board_identifier=self.page_url,
                http_status=getattr(exc, "status_code", None),
                message=str(exc),
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        if resp.not_modified:
            health = self._record_health(
                status=AdapterStatus.HEALTHY,
                company=self.company_name,
                board_identifier=self.page_url,
                http_status=304,
                message="Not modified (304)",
            )
            return DiscoveryResult(
                source_key=self.source_key,
                health=health,
                not_modified=True,
                etag=resp.etag,
                last_modified=resp.last_modified,
            )

        raw_postings = extract_job_postings_from_html(resp.text)
        jobs: list[NormalizedJob] = []
        for raw in raw_postings:
            try:
                norm = self.normalize_job(raw)
                if self.validate_job(norm):
                    jobs.append(norm)
            except Exception:
                continue

        health = self._record_health(
            status=AdapterStatus.HEALTHY,
            company=self.company_name,
            board_identifier=self.page_url,
            http_status=resp.status_code,
            message=f"Extracted {len(jobs)} JSON-LD JobPostings",
            jobs_found=len(jobs),
        )
        return DiscoveryResult(
            source_key=self.source_key,
            jobs=jobs,
            health=health,
            authoritative=True,
            etag=resp.etag,
            last_modified=resp.last_modified,
        )
