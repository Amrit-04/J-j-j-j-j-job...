# Job Radar Architecture

Job Radar is a native Windows 11 Python 3.12 application for discovering, normalizing, deduplicating, scoring, and exporting Indian technology job opportunities, with native RSS portal integration for [Dossier](https://github.com/AienTech/dossier).

## System Overview

```text
+-----------------------------------------------------------------------+
| Windows Task Scheduler (AtLogOn, InteractiveToken, LeastPrivilege)    |
|  - Checks psutil.boot_time() in Asia/Kolkata (>= 09:00 AM IST)        |
|  - Acquires exclusive ProcessLock (%LOCALAPPDATA%\JobRadar\locks)     |
|  - Verifies daily attempt ledger & runs bounded network readiness     |
|  - Writes persistent logs to %LOCALAPPDATA%\JobRadar\logs\startup.log |
+----------------------------------+------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+
| Hardened Collection Pipeline (src/job_radar/collectors/pipeline.py)   |
|  - SafeHttpClient: manual redirects, per-hop HTTPS/URL validation,    |
|    cross-origin credential stripping, connect-time DNS IP pinning     |
|  - Modular Adapters: Greenhouse, Lever (Global/EU), Ashby, JSON-LD,   |
|    RSS/Atom, Email Alerts (.eml)                                      |
+----------------------------------+------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+
| Normalization, India Eligibility, Deduplication & Scoring             |
|  - HTML sanitization (bleach) + SHA-256 description fingerprint       |
|  - Conservative India eligibility (explicit posting evidence only)    |
|  - 5-tier cross-source deduplication (no false merges)                |
|  - Deterministic 100-pt relevance engine (SDE, AI/ML, Data Science)   |
+----------------------------------+------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+
| SQLite Storage (%LOCALAPPDATA%\JobRadar\job_radar.db, WAL mode)       |
|  - Authoritative empty-response reconciliation (failures never expire)|
|  - Deterministic ordered pagination + shared count/row filters        |
+-------------------+---------------------------------+-----------------+
                    |                                 |
                    v                                 v
+------------------------------------+  +-------------------------------+
| Local Dashboard (127.0.0.1:8765)   |  | Dossier HTTPS Feed (0.0.0.0:  |
|  - Overview, Jobs, Filters, Detail |  | 8443/dossier/feed.xml)        |
|  - Saved/Dismissed, Exports, Setup |  |  - ACL-hardened CA & key      |
+------------------------------------+  |  - Bearer token auth          |
                                        |  - Offset-paginated RSS 2.0   |
                                        +-------------------------------+
```

## Security Controls

### Outbound SSRF, Redirect, and DNS Rebinding Protection

Implemented in `src/job_radar/security/url_safety.py` and `src/job_radar/adapters/http_client.py`:
- **Manual Redirect Validation**: Automatic redirects are disabled (`follow_redirects=False`). Every redirect hop (`301/302/303/307/308`) is validated before connecting up to a bounded hop limit (`max_redirects=5`), rejecting redirect loops, HTTPS-to-HTTP downgrades, embedded credentials (`user:pass@`), malformed ports, local hostnames (`.localhost`, `.local`, `.internal`, `.lan`, `.home.arpa`, `.localdomain`), and non-public IPv4/IPv6/IPv4-mapped IPv6 literals.
- **Cross-Origin Header Stripping**: Sensitive headers (`Authorization`, `Proxy-Authorization`, `Cookie`) are stripped before following redirects to a different `(scheme, host, port)` origin.
- **Connect-Time DNS Pinning**: `PinnedPublicNetworkBackend` wraps `httpcore.AnyIOBackend.connect_tcp()` to resolve and validate *all* A/AAAA addresses right at TCP connection time (rejecting mixed public+private answers and CGNAT/link-local/loopback/ULA ranges), then connects directly to the pinned public IP while preserving the original hostname for TLS SNI, certificate verification, and the HTTP `Host` header.

### India Eligibility Classification

Implemented in `src/job_radar/filters/india.py`:
- Job-level `india_eligible` (`True` / `False` / `None`) is determined strictly from explicit posting location or explicit work-eligibility statements in the posting text.
- Company headquarters (`company_country`) is retained as metadata only and **never** establishes job-level India eligibility.
- Unqualified `"Remote"`, missing locations (even at India-headquartered companies), APAC remote without India, and worldwide remote without explicit India work eligibility remain **Unconfirmed** (`None`) and reviewable rather than guessed or discarded.
- Explicit foreign-only roles (`Remote - US only`, `London, UK`, etc.) are marked **Not eligible** (`False`).
