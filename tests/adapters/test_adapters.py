"""Tests for all source adapters, malformed payloads, RSS/Atom, JSON-LD, and .eml imports."""

from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path

import httpx

from job_radar.adapters import (
    AshbyAdapter,
    EmailAlertAdapter,
    GreenhouseAdapter,
    JsonLdAdapter,
    LeverAdapter,
    RssFeedAdapter,
    SafeHttpClient,
)
from job_radar.config import HttpConfig
from job_radar.models.job import AdapterStatus


def _mock_client(handler) -> SafeHttpClient:
    return SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(handler),
        allow_private_urls=False,
    )


async def test_greenhouse_adapter_parses_jobs_and_html_entities() -> None:
    payload = {
        "jobs": [
            {
                "id": 1001,
                "title": "Software Engineer - Backend",
                "location": {"name": "Bengaluru, India"},
                "departments": [{"name": "Core Platform"}],
                "content": "&lt;p&gt;Build distributed systems in Python, Go, Kafka, and PostgreSQL. 0-2 years experience.&lt;/p&gt;",
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/1001?gh_src=abc",
                "first_published": "2026-12-01T10:00:00Z",
                "metadata": [{"name": "Employment Type", "value": "Full-time"}],
            },
            {
                # Incomplete job missing description and salary
                "id": 1002,
                "title": "Platform Engineer",
                "location": {"name": ""},
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/1002",
            },
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload, headers={"ETag": '"gh-1"'})

    async with _mock_client(handler) as client:
        adp = GreenhouseAdapter(board_token="acme", company_name="Acme", http_client=client, company_country="IN")
        res = await adp.discover_jobs()

    assert res.health.status == AdapterStatus.HEALTHY
    assert res.etag == '"gh-1"'
    assert len(res.jobs) == 2
    j1, j2 = res.jobs
    assert j1.city == "Bengaluru"
    assert j1.country == "IN"
    assert j1.india_eligible is True
    assert j1.employment_type == "full_time"
    assert "Python" in j1.skills
    assert "Kafka" in j1.skills
    assert j1.canonical_url == "https://boards.greenhouse.io/acme/jobs/1001"
    # Incomplete job keeps missing values as None rather than inventing them
    assert j2.description_text is None
    assert j2.salary_min is None
    assert j2.salary_max is None


async def test_greenhouse_malformed_json_returns_degraded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="{broken json", headers={"content-type": "application/json"})

    async with _mock_client(handler) as client:
        adp = GreenhouseAdapter(board_token="acme", company_name="Acme", http_client=client)
        res = await adp.discover_jobs()

    assert res.health.status == AdapterStatus.DEGRADED
    assert res.jobs == []


async def test_lever_adapter_eu_and_pagination() -> None:
    page1 = [
        {
            "id": f"lv-{i}",
            "text": "Backend Engineer",
            "categories": {
                "location": "Hyderabad, India",
                "department": "Engineering",
                "commitment": "Full-time",
            },
            "workplaceType": "hybrid",
            "description": "<p>Work with Python and Redis.</p>",
            "lists": [{"text": "Requirements", "content": "<li>SQL</li><li>Docker</li>"}],
            "hostedUrl": f"https://jobs.eu.lever.co/eurocorp/lv-{i}",
            "applyUrl": f"https://jobs.eu.lever.co/eurocorp/lv-{i}/apply",
            "createdAt": 1764500000000,
        }
        for i in range(2)
    ]
    page2 = [
        {
            "id": "lv-2",
            "text": "ML Engineer",
            "categories": {"location": "Remote - India"},
            "workplaceType": "remote",
            "descriptionPlain": "PyTorch and LLM serving.",
            "hostedUrl": "https://jobs.eu.lever.co/eurocorp/lv-2",
            "createdAt": 1764500000000,
        }
    ]
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "skip=0" in str(request.url):
            return httpx.Response(200, json=page1)
        return httpx.Response(200, json=page2)

    async with _mock_client(handler) as client:
        adp = LeverAdapter(
            site="eurocorp",
            company_name="EuroCorp",
            http_client=client,
            region="eu",
            page_size=2,
        )
        res = await adp.discover_jobs()

    assert res.health.status == AdapterStatus.HEALTHY
    assert all("api.eu.lever.co" in u for u in seen_urls)
    assert len(res.jobs) == 3
    assert res.jobs[0].city == "Hyderabad"
    assert res.jobs[2].is_remote is True


async def test_ashby_adapter_extracts_compensation_and_handles_bad_json() -> None:
    payload = {
        "jobs": [
            {
                "id": "ash-1",
                "title": "Applied AI Engineer",
                "department": "AI",
                "team": "Agents",
                "employmentType": "FullTime",
                "location": "Bengaluru, Karnataka",
                "isRemote": False,
                "workplaceType": "Hybrid",
                "publishedAt": "2026-12-02T09:00:00Z",
                "jobUrl": "https://jobs.ashbyhq.com/sarvam/ash-1",
                "applyUrl": "https://jobs.ashbyhq.com/sarvam/ash-1/application",
                "descriptionHtml": "<p>Build LLM &amp; RAG systems with PyTorch and LangGraph.</p>",
                "compensation": {
                    "summaryComponents": [
                        {
                            "compensationType": "Salary",
                            "minValue": 2400000,
                            "maxValue": 3600000,
                            "currencyCode": "INR",
                            "interval": "YEAR",
                        }
                    ]
                },
            }
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "broken" in str(request.url):
            return httpx.Response(200, text="not-json", headers={"content-type": "application/json"})
        return httpx.Response(200, json=payload)

    async with _mock_client(handler) as client:
        adp = AshbyAdapter(board_name="sarvam", company_name="Sarvam AI", http_client=client)
        res = await adp.discover_jobs()
        bad = AshbyAdapter(board_name="broken", company_name="Broken", http_client=client)
        bad_res = await bad.discover_jobs()

    assert res.health.status == AdapterStatus.HEALTHY
    assert len(res.jobs) == 1
    j = res.jobs[0]
    assert j.salary_min == 2400000.0
    assert j.salary_max == 3600000.0
    assert j.salary_currency == "INR"
    assert j.city == "Bengaluru"
    assert "RAG" in j.skills
    assert bad_res.health.status == AdapterStatus.DEGRADED


async def test_jsonld_extractor_objects_arrays_graph_itemlist_and_robots() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@graph": [
          {
            "@type": "ItemList",
            "itemListElement": [
              {
                "@type": "ListItem",
                "item": {
                  "@type": "JobPosting",
                  "identifier": {"value": "jld-1"},
                  "title": "Quantitative Researcher",
                  "hiringOrganization": {"name": "QuantFin India"},
                  "jobLocation": {
                    "@type": "Place",
                    "address": {
                      "@type": "PostalAddress",
                      "addressLocality": "Mumbai",
                      "addressRegion": "Maharashtra",
                      "addressCountry": "IN"
                    }
                  },
                  "datePosted": "2026-12-03",
                  "employmentType": "FULL_TIME",
                  "url": "https://careers.quantfin.example/jobs/jld-1",
                  "description": "<p>Statistical modelling in Python and C++.</p>"
                }
              }
            ]
          }
        ]
      }
      </script>
      <script type="application/ld+json">
      [
        {
          "@type": "JobPosting",
          "title": "Data Scientist",
          "hiringOrganization": "DataCo",
          "jobLocationType": "TELECOMMUTE",
          "applicantLocationRequirements": {"@type": "Country", "name": "India"},
          "url": "https://careers.quantfin.example/jobs/jld-2",
          "description": "Time series forecasting and Scikit-learn."
        }
      ]
      </script>
      <script type="application/ld+json">{ invalid json here </script>
    </head><body></body></html>
    """

    def allow_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    def disallow_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /careers\n")
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    async with _mock_client(allow_handler) as client:
        adp = JsonLdAdapter(
            page_url="https://careers.quantfin.example/careers",
            company_name="QuantFin",
            http_client=client,
        )
        res = await adp.discover_jobs()

    assert res.health.status == AdapterStatus.HEALTHY
    assert len(res.jobs) == 2
    assert res.jobs[0].city == "Mumbai"
    assert res.jobs[1].is_remote is True
    assert res.jobs[1].india_eligible is True

    async with _mock_client(disallow_handler) as client:
        blocked = JsonLdAdapter(
            page_url="https://careers.quantfin.example/careers",
            company_name="QuantFin",
            http_client=client,
        )
        blocked_res = await blocked.discover_jobs()

    assert blocked_res.health.status == AdapterStatus.UNAVAILABLE
    assert "robots.txt" in (blocked_res.health.message or "")


async def test_rss_and_atom_adapter_handles_cdata_and_malformed_xml() -> None:
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Startup India Jobs</title>
        <item>
          <guid>rss-1</guid>
          <title>SDE Backend & Platform</title>
          <link>https://jobs.startup.example/1</link>
          <pubDate>Wed, 03 Dec 2026 10:00:00 +0530</pubDate>
          <description><![CDATA[<p>Go, PostgreSQL & Redis in Pune, India.</p>]]></description>
        </item>
      </channel>
    </rss>"""

    atom_xml = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>AI Labs</title>
      <entry>
        <id>atom-1</id>
        <title>LLM Engineer</title>
        <link rel="alternate" href="https://ailabs.example/jobs/1" />
        <published>2026-12-03T12:00:00Z</published>
        <author><name>AI Labs</name></author>
        <content type="html">&lt;p&gt;Remote - India. Transformers and vLLM.&lt;/p&gt;</content>
      </entry>
    </feed>"""

    def handler(request: httpx.Request) -> httpx.Response:
        if "atom" in str(request.url):
            return httpx.Response(200, text=atom_xml, headers={"content-type": "application/atom+xml"})
        return httpx.Response(200, text=rss_xml, headers={"content-type": "application/rss+xml"})

    async with _mock_client(handler) as client:
        rss_adp = RssFeedAdapter(feed_url="https://jobs.startup.example/rss.xml", company_name="Startup", http_client=client)
        atom_adp = RssFeedAdapter(feed_url="https://ailabs.example/atom.xml", company_name="AI Labs", http_client=client)
        r1 = await rss_adp.discover_jobs()
        r2 = await atom_adp.discover_jobs()

    assert len(r1.jobs) == 1
    assert r1.jobs[0].title == "SDE Backend & Platform"
    assert "PostgreSQL" in r1.jobs[0].skills
    assert len(r2.jobs) == 1
    assert r2.jobs[0].company == "AI Labs"
    assert r2.jobs[0].posted_at is not None


async def test_email_alert_eml_importer(tmp_path: Path) -> None:
    msg = EmailMessage()
    msg["Subject"] = "Naukri Job Alert: 2 new Python Backend jobs"
    msg["From"] = "alerts@naukri.com"
    msg["Date"] = "Thu, 04 Dec 2026 09:30:00 +0530"
    msg.set_content("View jobs online")
    msg.add_alternative(
        """
        <html><body>
          <div><a href="https://www.naukri.com/job-listings-backend-123">Junior Backend Engineer</a> at FinStack India - Bengaluru</div>
          <div><a href="https://www.naukri.com/unsubscribe">Unsubscribe</a></div>
        </body></html>
        """,
        subtype="html",
    )
    eml_file = tmp_path / "alert.eml"
    eml_file.write_bytes(msg.as_bytes())

    adp = EmailAlertAdapter(eml_path=eml_file)
    res = await adp.discover_jobs()
    assert res.health.status == AdapterStatus.HEALTHY
    assert len(res.jobs) == 1
    assert res.jobs[0].title == "Junior Backend Engineer"
    assert res.jobs[0].source == "email:naukri"
    assert res.jobs[0].application_url == "https://www.naukri.com/job-listings-backend-123"
