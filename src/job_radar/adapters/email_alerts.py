"""Manual .eml job-alert importer for portals without public APIs/feeds."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.models.job import AdapterStatus, NormalizedJob
from job_radar.normalizers.job_normalizer import normalize_job

_PORTAL_DOMAINS: dict[str, str] = {
    "naukri.com": "Naukri",
    "foundit.in": "Foundit",
    "instahyre.com": "Instahyre",
    "cutshort.io": "Cutshort",
    "hirist.tech": "Hirist",
    "hirist.com": "Hirist",
    "wellfound.com": "Wellfound",
    "iimjobs.com": "IIMJobs",
    "unstop.com": "Unstop",
}

_UNSUBSCRIBE_RE = re.compile(
    r"(unsubscribe|manage\s+alerts?|privacy\s+policy|terms|help|settings|view\s+in\s+browser|logo|facebook|twitter|linkedin|instagram)",
    re.IGNORECASE,
)


def _detect_portal(sender: str, urls: list[str]) -> str:
    combined = f"{sender} {' '.join(urls)}".lower()
    for domain, label in _PORTAL_DOMAINS.items():
        if domain in combined:
            return label
    return "EmailAlert"


class EmailAlertAdapter(SourceAdapter):
    """Parse local .eml job-alert files without accessing private mailbox credentials."""

    adapter_name = "email_alert"

    def __init__(self, *, eml_path: Path) -> None:
        super().__init__(source_key=f"email_alert:{eml_path}")
        self.eml_path = eml_path

    def parse_eml_file(self, file_path: Path) -> list[dict[str, Any]]:
        raw_bytes = file_path.read_bytes()
        msg = BytesParser(policy=policy.default).parsebytes(raw_bytes)
        subject = str(msg.get("Subject") or "").strip()
        sender = str(msg.get("From") or "").strip()
        date_hdr = msg.get("Date")
        posted_at: dt.datetime | None = None
        if date_hdr:
            try:
                parsed = parsedate_to_datetime(str(date_hdr))
                posted_at = parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
            except (TypeError, ValueError):
                pass

        html_body: str | None = None
        text_body: str | None = None
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                if ctype == "text/html" and html_body is None:
                    html_body = part.get_content()
                elif ctype == "text/plain" and text_body is None:
                    text_body = part.get_content()
        else:
            ctype = msg.get_content_type()
            content = msg.get_content()
            if ctype == "text/html":
                html_body = content
            elif isinstance(content, str):
                text_body = content

        items: list[dict[str, Any]] = []
        if html_body:
            soup = BeautifulSoup(html_body, "lxml")
            anchors = soup.find_all("a", href=True)
            all_urls = [str(a["href"]) for a in anchors]
            portal = _detect_portal(sender, all_urls)

            seen_urls: set[str] = set()
            for a in anchors:
                href = str(a["href"]).strip()
                link_text = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
                if not href.startswith(("http://", "https://")):
                    continue
                if len(link_text) < 4 or _UNSUBSCRIBE_RE.search(link_text) or _UNSUBSCRIBE_RE.search(href):
                    continue
                if href in seen_urls:
                    continue
                seen_urls.add(href)

                # Look at immediate parent container text for company/location clues
                parent_text = ""
                if a.parent:
                    parent_text = re.sub(r"\s+", " ", a.parent.get_text(" | ", strip=True))
                company = portal
                location = None
                m_at = re.search(r"\bat\s+([A-Z][A-Za-z0-9 &.-]{1,50})", parent_text)
                if m_at:
                    company = m_at.group(1).strip()
                items.append(
                    {
                        "id": hashlib.sha256(f"{file_path.name}|{href}".encode()).hexdigest()[:20],
                        "title": link_text,
                        "company": company,
                        "location": location,
                        "url": href,
                        "description_html": f"<p>Imported from {portal} alert email ({subject})</p><p>{parent_text}</p>",
                        "posted_at": posted_at,
                        "portal": portal,
                        "subject": subject,
                    }
                )

        if not items and text_body:
            urls = re.findall(r"https?://[^\s<>\"']+", text_body)
            portal = _detect_portal(sender, urls)
            clean_subject = re.sub(r"^(?:job alert|new jobs?)\s*[:-]\s*", "", subject, flags=re.IGNORECASE).strip()
            items.append(
                {
                    "id": hashlib.sha256(f"{file_path.name}|{subject}".encode()).hexdigest()[:20],
                    "title": clean_subject or f"Job Alert from {portal}",
                    "company": portal,
                    "location": None,
                    "url": urls[0] if urls else None,
                    "description_text": text_body.strip(),
                    "posted_at": posted_at,
                    "portal": portal,
                    "subject": subject,
                }
            )
        return items

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        url = raw.get("url")
        domain = urlparse(url).netloc if isinstance(url, str) and url else "email"
        job = NormalizedJob(
            external_id=str(raw["id"]),
            source=f"email:{raw.get('portal', 'alert').lower()}",
            source_board=domain,
            source_url=url,
            company=str(raw.get("company") or "Unknown"),
            title=str(raw.get("title") or "").strip(),
            description_html=raw.get("description_html"),
            description_text=raw.get("description_text"),
            location=raw.get("location"),
            posted_at=raw.get("posted_at"),
            application_url=url,
            raw_metadata={"subject": raw.get("subject"), "portal": raw.get("portal")},
        )
        return normalize_job(job, company_country="IN")

    async def discover_jobs(
        self,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> DiscoveryResult:
        if not self.eml_path.exists():
            health = self._record_health(
                status=AdapterStatus.UNAVAILABLE,
                message=f"Path does not exist: {self.eml_path}",
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        files = (
            sorted(self.eml_path.glob("*.eml"))
            if self.eml_path.is_dir()
            else [self.eml_path]
        )
        jobs: list[NormalizedJob] = []
        for f in files:
            try:
                for raw in self.parse_eml_file(f):
                    norm = self.normalize_job(raw)
                    if self.validate_job(norm):
                        jobs.append(norm)
            except Exception:
                continue

        health = self._record_health(
            status=AdapterStatus.HEALTHY,
            message=f"Imported {len(jobs)} jobs from {len(files)} .eml file(s)",
            jobs_found=len(jobs),
        )
        return DiscoveryResult(source_key=self.source_key, jobs=jobs, health=health)
