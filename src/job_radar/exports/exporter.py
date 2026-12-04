"""CSV, JSON, RSS 2.0, and Atom exporters backed by normalized SQLite records."""

from __future__ import annotations

import csv
import datetime as dt
import html
import io
import json
from email.utils import format_datetime
from typing import Any
from xml.etree import ElementTree as ET

_JR_NS = "https://job-radar.selfhosted.invalid/ns/1.0"
_CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
_ATOM_NS = "http://www.w3.org/2005/Atom"


def _parse_iso(val: str | None) -> dt.datetime | None:
    if not val:
        return None
    try:
        parsed = dt.datetime.fromisoformat(val.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    except ValueError:
        return None


def _format_salary(job: dict[str, Any]) -> str:
    smin = job.get("salary_min")
    smax = job.get("salary_max")
    curr = job.get("salary_currency") or ""
    period = job.get("salary_period") or ""
    if smin is None and smax is None:
        return ""
    if smin is not None and smax is not None and round(smin) != round(smax):
        rng = f"{int(round(smin)):,}–{int(round(smax)):,}"
    else:
        val = smin if smin is not None else smax
        rng = f"{int(round(val)):,}"
    parts = [p for p in (curr, rng, f"per {period}" if period else "") if p]
    return " ".join(parts)


def export_csv(jobs: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    fields = [
        "id",
        "title",
        "company",
        "location",
        "city",
        "state",
        "country",
        "remote_eligibility",
        "india_eligible",
        "employment_type",
        "experience_min",
        "experience_max",
        "salary_min",
        "salary_max",
        "salary_currency",
        "categories",
        "sde_score",
        "aiml_score",
        "datascience_score",
        "skills",
        "status",
        "posted_at",
        "first_seen_at",
        "primary_source",
        "application_url",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for job in jobs:
        scores = job.get("scores", {})
        writer.writerow(
            {
                "id": job["id"],
                "title": job["title"],
                "company": job["company"],
                "location": job.get("location") or "",
                "city": job.get("city") or "",
                "state": job.get("state") or "",
                "country": job.get("country") or "",
                "remote_eligibility": job.get("remote_eligibility") or "unknown",
                "india_eligible": job.get("india_eligible"),
                "employment_type": job.get("employment_type") or "",
                "experience_min": job.get("experience_min") if job.get("experience_min") is not None else "",
                "experience_max": job.get("experience_max") if job.get("experience_max") is not None else "",
                "salary_min": job.get("salary_min") if job.get("salary_min") is not None else "",
                "salary_max": job.get("salary_max") if job.get("salary_max") is not None else "",
                "salary_currency": job.get("salary_currency") or "",
                "categories": ",".join(job.get("categories") or []),
                "sde_score": scores.get("sde", {}).get("score", ""),
                "aiml_score": scores.get("aiml", {}).get("score", ""),
                "datascience_score": scores.get("datascience", {}).get("score", ""),
                "skills": ",".join(job.get("skills") or []),
                "status": job.get("status") or "",
                "posted_at": job.get("posted_at") or "",
                "first_seen_at": job.get("first_seen_at") or "",
                "primary_source": job.get("primary_source") or "",
                "application_url": job.get("application_url") or "",
            }
        )
    return buf.getvalue()


def export_json(jobs: list[dict[str, Any]]) -> str:
    payload = {
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "count": len(jobs),
        "jobs": jobs,
    }
    return json.dumps(payload, indent=2, default=str)


def _remote_flag_str(job: dict[str, Any]) -> str:
    elig = str(job.get("remote_eligibility") or "unknown")
    if elig in ("remote_india", "remote_worldwide", "remote_region") or job.get("is_remote") is True:
        return "true"
    if elig in ("on_site", "hybrid") or job.get("is_remote") is False:
        return "false"
    return "unknown"


def export_rss(
    jobs: list[dict[str, Any]],
    *,
    title: str = "Job Radar India Feed",
    link: str = "http://127.0.0.1:8765/",
    description: str = "Normalized Indian technology job opportunities discovered by Job Radar.",
    total_count: int | None = None,
) -> str:
    """Generate a valid RSS 2.0 feed with stable GUIDs and structured jr:* fields for Dossier."""
    ET.register_namespace("jr", _JR_NS)
    ET.register_namespace("content", _CONTENT_NS)

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = title
    ET.SubElement(channel, "link").text = link
    ET.SubElement(channel, "description").text = description
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(dt.datetime.now(dt.UTC))
    if total_count is not None:
        ET.SubElement(channel, f"{{{_JR_NS}}}total").text = str(total_count)

    for job in jobs:
        item = ET.SubElement(channel, "item")
        guid_text = f"job-radar:{job['canonical_key']}"
        guid_el = ET.SubElement(item, "guid", {"isPermaLink": "false"})
        guid_el.text = guid_text

        ET.SubElement(item, "title").text = str(job["title"])
        apply_url = str(job.get("application_url") or job.get("canonical_url") or link)
        ET.SubElement(item, "link").text = apply_url

        pub_dt = _parse_iso(job.get("posted_at")) or _parse_iso(job.get("first_seen_at")) or dt.datetime.now(dt.UTC)
        ET.SubElement(item, "pubDate").text = format_datetime(pub_dt)

        desc_html = job.get("description_html") or (
            f"<p>{html.escape(job.get('description_text') or '')}</p>"
            if job.get("description_text")
            else f"<p>{html.escape(str(job['title']))} at {html.escape(str(job['company']))}</p>"
        )
        ET.SubElement(item, "description").text = desc_html

        # Structured Job Radar namespace elements read by Dossier's XML parser (jr:*)
        ET.SubElement(item, f"{{{_JR_NS}}}jobId").text = str(job["id"])
        ET.SubElement(item, f"{{{_JR_NS}}}company").text = str(job["company"])
        loc_str = job.get("location") or (
            f"{job['city']}, India" if job.get("city") else ("India" if job.get("country") == "IN" else "")
        )
        ET.SubElement(item, f"{{{_JR_NS}}}location").text = loc_str
        ET.SubElement(item, f"{{{_JR_NS}}}remote").text = _remote_flag_str(job)
        ET.SubElement(item, f"{{{_JR_NS}}}remoteEligibility").text = str(
            job.get("remote_eligibility") or "unknown"
        )
        if job.get("employment_type"):
            ET.SubElement(item, f"{{{_JR_NS}}}employmentType").text = str(job["employment_type"])
        sal_text = _format_salary(job)
        if sal_text:
            ET.SubElement(item, f"{{{_JR_NS}}}salary").text = sal_text
        ET.SubElement(item, f"{{{_JR_NS}}}via").text = str(job.get("primary_source") or "job-radar")
        ET.SubElement(item, f"{{{_JR_NS}}}applyUrl").text = apply_url
        if job.get("categories"):
            ET.SubElement(item, f"{{{_JR_NS}}}categories").text = ",".join(job["categories"])

    xml_bytes = ET.tostring(rss, encoding="utf-8", xml_declaration=True)
    return xml_bytes.decode("utf-8")


def export_atom(
    jobs: list[dict[str, Any]],
    *,
    title: str = "Job Radar India Atom Feed",
    feed_id: str = "urn:job-radar:india:feed",
    link: str = "http://127.0.0.1:8765/",
) -> str:
    """Generate a valid Atom 1.0 feed."""
    ET.register_namespace("", _ATOM_NS)
    feed = ET.Element(f"{{{_ATOM_NS}}}feed")
    ET.SubElement(feed, f"{{{_ATOM_NS}}}id").text = feed_id
    ET.SubElement(feed, f"{{{_ATOM_NS}}}title").text = title
    ET.SubElement(feed, f"{{{_ATOM_NS}}}updated").text = dt.datetime.now(dt.UTC).isoformat()
    ET.SubElement(feed, f"{{{_ATOM_NS}}}link", {"href": link, "rel": "alternate"})

    for job in jobs:
        entry = ET.SubElement(feed, f"{{{_ATOM_NS}}}entry")
        ET.SubElement(entry, f"{{{_ATOM_NS}}}id").text = f"urn:job-radar:{job['canonical_key']}"
        ET.SubElement(entry, f"{{{_ATOM_NS}}}title").text = f"{job['title']} — {job['company']}"
        apply_url = str(job.get("application_url") or job.get("canonical_url") or link)
        ET.SubElement(entry, f"{{{_ATOM_NS}}}link", {"href": apply_url, "rel": "alternate"})

        updated_dt = _parse_iso(job.get("last_updated_at")) or _parse_iso(job.get("first_seen_at")) or dt.datetime.now(dt.UTC)
        published_dt = _parse_iso(job.get("posted_at")) or updated_dt
        ET.SubElement(entry, f"{{{_ATOM_NS}}}published").text = published_dt.isoformat()
        ET.SubElement(entry, f"{{{_ATOM_NS}}}updated").text = updated_dt.isoformat()

        author = ET.SubElement(entry, f"{{{_ATOM_NS}}}author")
        ET.SubElement(author, f"{{{_ATOM_NS}}}name").text = str(job["company"])

        content = ET.SubElement(entry, f"{{{_ATOM_NS}}}content", {"type": "html"})
        content.text = job.get("description_html") or job.get("description_text") or str(job["title"])

    xml_bytes = ET.tostring(feed, encoding="utf-8", xml_declaration=True)
    return xml_bytes.decode("utf-8")
