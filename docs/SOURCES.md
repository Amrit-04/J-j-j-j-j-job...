# Data Sources & Indian Portal Feasibility Report

Job Radar only collects from legitimate, authorized public APIs, permitted feeds, `robots.txt`-compliant Schema.org career pages, and manually imported `.eml` job-alert emails.

## Active ATS & Feed Adapters

| Adapter | Endpoint / Mechanism | Notes |
|---|---|---|
| `greenhouse` | `https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true` | Official public Job Board API; ETag/Last-Modified supported |
| `lever` / `lever_eu` | `https://api.lever.co/v0/postings/{site}?mode=json` & `api.eu.lever.co` | Official public Postings API with `skip`/`limit` pagination |
| `ashby` | `https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true` | Official public Job Posting API including compensation data |
| `jsonld` | `script[type="application/ld+json"]` (`JobPosting`, `@graph`, `ItemList`) | Checks `robots.txt` prior to fetching; never ignores `Disallow` |
| `rss` | Public RSS 2.0 & Atom feeds | Safe `defusedxml` parsing with malformed XML & CDATA recovery |
| `email_alert` | Local `.eml` files (`job-radar import-emails <path>`) | Parses received alert emails without touching mailbox credentials |

## Verified Company Registry (`config/companies.json`)

The registry retains **42 verified public boards** checked live across Greenhouse (32), Lever (5), and Ashby (5), covering Indian fintech, SaaS, AI startups, product teams, infrastructure vendors, and quantitative trading firms hiring in India.

Run `job-radar sources` to list all enabled and disabled boards, and `job-radar sources validate` to verify endpoint responses, response structure, HTTP status codes, and a summary grouped by ATS provider. Empty-but-valid boards are reported as `healthy` (`jobs_found = 0`).

## Indian Job Portals Feasibility Assessment

| Portal | Public API | Public Feed | Automated Access Permitted | Email Alert Import | Redistribution / Storage Notes | Status |
|---|---|---|---|---|---|---|
| **Naukri** (`naukri.com`) | None | None | No (Terms prohibit scraping; `robots.txt` blocks crawlers/AI bots; Cloudflare/anti-bot) | Yes (`.eml` supported) | Cannot redistribute or bulk-scrape listings | `TERMS_RESTRICTED` / `EMAIL_ALERT_IMPORT` |
| **Foundit** (`foundit.in`) | None | None | No (Terms prohibit scraping; `robots.txt` blocks `/seeker/*`, `/middleware/*`, `/penguin/api/*`) | Yes (`.eml` supported) | Cannot redistribute or bulk-scrape listings | `TERMS_RESTRICTED` / `EMAIL_ALERT_IMPORT` |
| **Instahyre** (`instahyre.com`) | None | None | No (Authenticated candidate matching; Terms prohibit automated extraction) | Yes (`.eml` supported) | Requires authenticated user access | `AUTHORIZED_ACCESS_REQUIRED` / `EMAIL_ALERT_IMPORT` |
| **Cutshort** (`cutshort.io`) | None | None | No (`robots.txt` disallows `/view/j/`, `/vj/`, `/apply/`, `/*?job_listing`) | Yes (`.eml` supported) | Automated job-detail scraping disallowed | `TERMS_RESTRICTED` / `EMAIL_ALERT_IMPORT` |
| **Hirist** (`hirist.tech`) | None | None | No (Terms prohibit automated scraping/harvesting) | Yes (`.eml` supported) | No authorized public API/feed | `TERMS_RESTRICTED` / `EMAIL_ALERT_IMPORT` |
| **Wellfound** (`wellfound.com`) | None (legacy API deprecated) | None | No (`robots.txt` disallows `/_jobs/`, `/*?jobId=*`, `/*?role=*`; Cloudflare gated) | Yes (`.eml` supported) | Automated collection prohibited | `TERMS_RESTRICTED` / `EMAIL_ALERT_IMPORT` |
| **IIMJobs** (`iimjobs.com`) | None | None | No (Terms prohibit automated scraping/redistribution) | Yes (`.eml` supported) | No authorized public API/feed | `TERMS_RESTRICTED` / `EMAIL_ALERT_IMPORT` |
| **Unstop** (`unstop.com`) | Undocumented internal endpoints only | None | No documented public developer API or RSS feed; Terms restrict unauthorized automated extraction/redistribution | Yes (`.eml` supported) | Do not abuse undocumented internal endpoints | `AUTHORIZED_ACCESS_REQUIRED` / `EMAIL_ALERT_IMPORT` |

For any of the portals above, subscribe to official job-alert emails in your mail client, save relevant alerts as `.eml` files, and run:

```powershell
.\.venv\Scripts\job-radar.exe import-emails path\to\alerts\
```
