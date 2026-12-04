"""Reusable RSS 2.0 and Atom feed adapter with resilient malformed-XML handling."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse
from xml.etree.ElementTree import Element

from bs4 import BeautifulSoup
from defusedxml import ElementTree as DefusedET

from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.adapters.http_client import HttpFetchError, SafeHttpClient
from job_radar.models.job import AdapterStatus, NormalizedJob
from job_radar.normalizers.job_normalizer import normalize_job

_UNESCAPED_AMP_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)")


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _parse_feed_date(value: str | None) -> dt.datetime | None:
    if not value or not value.strip():
        return None
    s = value.strip()
    try:
        parsed = parsedate_to_datetime(s)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    except (TypeError, ValueError):
        pass
    try:
        parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    except ValueError:
        return None


def _child_text(elem: Element, names: tuple[str, ...]) -> str | None:
    for child in elem:
        if _local_tag(child.tag) in names:
            txt = "".join(child.itertext()).strip()
            if txt:
                return txt
    return None


def _parse_with_defusedxml(xml_text: str) -> Element | None:
    cleaned = xml_text.lstrip("\ufeff").strip()
    try:
        return DefusedET.fromstring(cleaned)
    except Exception:
        # Attempt recovery for common unescaped ampersands outside CDATA
        repaired = _UNESCAPED_AMP_RE.sub("&amp;", cleaned)
        try:
            return DefusedET.fromstring(repaired)
        except Exception:
            return None


def parse_feed_items(xml_text: str, *, default_company: str = "") -> list[dict[str, Any]]:
    """Parse RSS 2.0 or Atom XML (including CDATA and malformed XML fallback) into raw entry dicts."""
    root = _parse_with_defusedxml(xml_text)
    entries: list[dict[str, Any]] = []

    if root is not None:
        root_name = _local_tag(root.tag)
        if root_name == "rss":
            channel = next((c for c in root if _local_tag(c.tag) == "channel"), None)
            if channel is None:
                return []
            feed_title = _child_text(channel, ("title",)) or default_company
            for item in channel:
                if _local_tag(item.tag) != "item":
                    continue
                entries.append(
                    {
                        "id": _child_text(item, ("guid", "id", "link")),
                        "title": _child_text(item, ("title",)),
                        "link": _child_text(item, ("link", "applyurl")),
                        "description": _child_text(item, ("encoded", "description", "summary")),
                        "published": _child_text(item, ("pubdate", "published", "updated", "date")),
                        "company": _child_text(item, ("company", "author", "creator")) or feed_title,
                        "location": _child_text(item, ("location", "place")),
                        "category": _child_text(item, ("category",)),
                    }
                )
            return entries

        if root_name == "feed":
            feed_title = _child_text(root, ("title",)) or default_company
            for entry in root:
                if _local_tag(entry.tag) != "entry":
                    continue
                link: str | None = None
                for child in entry:
                    if _local_tag(child.tag) == "link":
                        href = child.attrib.get("href")
                        rel = child.attrib.get("rel", "alternate")
                        if href and rel in ("alternate", ""):
                            link = href
                            break
                        if href and not link:
                            link = href
                        if child.text and not link:
                            link = child.text.strip()
                author_name: str | None = None
                for child in entry:
                    if _local_tag(child.tag) == "author":
                        author_name = _child_text(child, ("name",)) or (
                            child.text.strip() if child.text else None
                        )
                entries.append(
                    {
                        "id": _child_text(entry, ("id",)) or link,
                        "title": _child_text(entry, ("title",)),
                        "link": link,
                        "description": _child_text(entry, ("content", "summary")),
                        "published": _child_text(entry, ("published", "updated")),
                        "company": _child_text(entry, ("company",)) or author_name or feed_title,
                        "location": _child_text(entry, ("location",)),
                        "category": _child_text(entry, ("category",)),
                    }
                )
            return entries

    # Tolerant BeautifulSoup XML fallback for severely broken feeds
    soup = BeautifulSoup(xml_text, "lxml-xml")
    items = soup.find_all("item") or soup.find_all("entry")
    for node in items:
        title_el = node.find("title")
        link_el = node.find("link")
        link_val = None
        if link_el:
            link_val = link_el.get("href") or link_el.get_text(strip=True)
        guid_el = node.find("guid") or node.find("id")
        desc_el = (
            node.find("content:encoded")
            or node.find("description")
            or node.find("content")
            or node.find("summary")
        )
        date_el = node.find("pubDate") or node.find("published") or node.find("updated")
        comp_el = node.find("company") or node.find("author")
        loc_el = node.find("location")
        entries.append(
            {
                "id": (guid_el.get_text(strip=True) if guid_el else None) or link_val,
                "title": title_el.get_text(strip=True) if title_el else None,
                "link": link_val,
                "description": desc_el.get_text() if desc_el else None,
                "published": date_el.get_text(strip=True) if date_el else None,
                "company": (comp_el.get_text(strip=True) if comp_el else None) or default_company,
                "location": loc_el.get_text(strip=True) if loc_el else None,
            }
        )
    return entries


class RssFeedAdapter(SourceAdapter):
    """Adapter for public RSS 2.0 and Atom job feeds."""

    adapter_name = "rss"

    def __init__(
        self,
        *,
        feed_url: str,
        company_name: str,
        http_client: SafeHttpClient,
        company_country: str | None = None,
    ) -> None:
        super().__init__(source_key=f"rss:{feed_url}")
        self.feed_url = feed_url
        self.company_name = company_name
        self.http_client = http_client
        self.company_country = company_country

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        title = str(raw.get("title") or "").strip()
        company = str(raw.get("company") or self.company_name).strip() or self.company_name
        link = raw.get("link")
        link_str = str(link).strip() if isinstance(link, str) and link.strip() else None

        ext_id = str(raw.get("id") or "").strip()
        if not ext_id:
            ext_id = hashlib.sha256(f"{company}|{title}|{link_str or ''}".encode()).hexdigest()[:20]

        desc = raw.get("description")
        desc_html = str(desc) if isinstance(desc, str) and desc.strip() else None

        job = NormalizedJob(
            external_id=ext_id,
            source="rss",
            source_board=urlparse(self.feed_url).netloc,
            source_url=self.feed_url,
            company=company,
            title=title,
            department=str(raw.get("category")).strip() if raw.get("category") else None,
            description_html=desc_html,
            location=str(raw.get("location")).strip() if raw.get("location") else None,
            posted_at=_parse_feed_date(raw.get("published")),
            application_url=link_str,
            raw_metadata={"feed_url": self.feed_url},
        )
        return normalize_job(job, company_country=self.company_country)

    async def discover_jobs(
        self,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> DiscoveryResult:
        try:
            resp = await self.http_client.get_text(
                self.feed_url,
                etag=etag,
                last_modified=last_modified,
                expected_types=(
                    "application/rss+xml",
                    "application/atom+xml",
                    "application/xml",
                    "text/xml",
                    "text/plain",
                ),
            )
        except (HttpFetchError, ValueError) as exc:
            health = self._record_health(
                status=AdapterStatus.UNAVAILABLE,
                company=self.company_name,
                board_identifier=self.feed_url,
                http_status=getattr(exc, "status_code", None),
                message=str(exc),
            )
            return DiscoveryResult(source_key=self.source_key, health=health)

        if resp.not_modified:
            health = self._record_health(
                status=AdapterStatus.HEALTHY,
                company=self.company_name,
                board_identifier=self.feed_url,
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

        root = _parse_with_defusedxml(resp.text)
        valid_feed_root = root is not None and _local_tag(root.tag) in ("rss", "feed")
        raw_items = parse_feed_items(resp.text, default_company=self.company_name)

        if not valid_feed_root and not raw_items:
            health = self._record_health(
                status=AdapterStatus.DEGRADED,
                company=self.company_name,
                board_identifier=self.feed_url,
                http_status=resp.status_code,
                message="Malformed or unrecognized RSS/Atom XML",
            )
            return DiscoveryResult(source_key=self.source_key, health=health, authoritative=False)

        jobs: list[NormalizedJob] = []
        for raw in raw_items:
            if not raw.get("title"):
                continue
            try:
                norm = self.normalize_job(raw)
                if self.validate_job(norm):
                    jobs.append(norm)
            except Exception:
                continue

        health = self._record_health(
            status=AdapterStatus.HEALTHY,
            company=self.company_name,
            board_identifier=self.feed_url,
            http_status=resp.status_code,
            message=f"Parsed {len(jobs)} feed entries",
            jobs_found=len(jobs),
        )
        return DiscoveryResult(
            source_key=self.source_key,
            jobs=jobs,
            health=health,
            authoritative=valid_feed_root,
            etag=resp.etag,
            last_modified=resp.last_modified,
        )
