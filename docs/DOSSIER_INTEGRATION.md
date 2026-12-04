# Dossier Integration Guide

Job Radar connects natively to [Dossier](https://github.com/AienTech/dossier) through Dossier's **custom portal RSS feed** mechanism (`kind: "feed"` in `src/lib/portals/format.ts`), without modifying or weakening Dossier's SSRF (`guardedLookup`) protections.

## Key Features

1. **Query-Aware Offset Pagination**: `exports/dossier-job-radar.json` uses Dossier's `offset` paging (`size: 50`, `total: "rss.channel.jr:total"`, `max: 2000`). `GET /dossier/feed.xml` accepts validated `offset` (`>= 0`) and `limit` (`1..100`), returning `<jr:total>` in `<channel>` and stable `<guid isPermaLink="false">job-radar:{canonical_key}</guid>` entries across pages.
2. **Dossier-Consistent Remote Filtering**: When `remoteOnly=true`, city filtering (`place`) is not applied to remote postings and on-site/hybrid postings are excluded, while `country=in` continues to require confirmed India eligibility (`india_eligible = 1`). When `remoteOnly=false`, standard city filtering is preserved.
3. **Bearer Token Auth & Windows ACLs**: Every `/dossier/feed.xml` request requires `Authorization: Bearer <token>`. The token is stored in `%LOCALAPPDATA%\JobRadar\secrets\dossier_feed_token.txt` with Windows ACLs restricted to your current user SID (and `SYSTEM`). Inside Dossier, the token is stored in Dossier's encrypted `secret` field (`fields.token`).
4. **Private Network / Docker Compatibility**: Dossier's `type: "server"` field allows reaching `https://host.docker.internal:8443` (or a LAN IP/hostname) via `ownHosts` without disabling SSRF protections for other portals.

## Setup Steps

### Step 1: Generate Certificates, Token & Portal Config

```powershell
.\.venv\Scripts\job-radar.exe dossier config
```

This creates:
- `exports/dossier-job-radar.json` (portable Dossier portal configuration — contains NO secrets)
- `%LOCALAPPDATA%\JobRadar\certs\job-radar-ca.crt` (local Root CA certificate)
- ACL-restricted `%LOCALAPPDATA%\JobRadar\certs\job-radar-ca.key`, `job-radar-server.crt`, `job-radar-server.key`
- ACL-restricted `%LOCALAPPDATA%\JobRadar\secrets\dossier_feed_token.txt`

### Step 2: Trust the Local CA Certificate in Your Dossier Docker Container (User Action Required)

Because Dossier runs inside Docker on Node.js, mount `%LOCALAPPDATA%\JobRadar\certs\job-radar-ca.crt` read-only into your Dossier `app` service and set `NODE_EXTRA_CA_CERTS` in your Dossier `compose.local.yml` (or override file):

```yaml
services:
  app:
    environment:
      NODE_EXTRA_CA_CERTS: /app/certs/job-radar-ca.crt
    volumes:
      - ${LOCALAPPDATA}/JobRadar/certs/job-radar-ca.crt:/app/certs/job-radar-ca.crt:ro
```

Then recreate/restart Dossier's `app` container (`docker compose up -d app`).

### Step 3: Allow Port 8443 on Private Network (Optional for LAN / Firewall)

Keep the Job Radar dashboard (`127.0.0.1:8765`) localhost-only. Only allow TCP `8443` (which exposes `/dossier/feed.xml` and `/dossier/health` exclusively):

```powershell
New-NetFirewallRule -DisplayName "JobRadar Dossier Feed (HTTPS 8443)" -Direction Inbound -Protocol TCP -LocalPort 8443 -Profile Private -Action Allow
```

### Step 4: Start Job Radar & Add Portal in Dossier (User Action Required)

1. Start Job Radar:
   ```powershell
   .\.venv\Scripts\job-radar.exe dashboard
   ```
2. Open Dossier (`http://localhost:3001`) → **Settings → Job search → Add portal**.
3. Upload `exports/dossier-job-radar.json`.
4. Keep **Job Radar HTTPS URL** as `https://host.docker.internal:8443` and paste the **Feed bearer token** copied from `http://127.0.0.1:8765/dossier-setup` (or `%LOCALAPPDATA%\JobRadar\secrets\dossier_feed_token.txt`).
5. Click **Test connection** in Dossier.

## Rotating the Bearer Token & Reconnecting Dossier

If you rotate the token:
1. Run `.\.venv\Scripts\job-radar.exe dossier config --rotate-token` (or click **Rotate Bearer Token** on `http://127.0.0.1:8765/dossier-setup`). The old token is invalidated immediately.
2. Copy the new token from `http://127.0.0.1:8765/dossier-setup` (or `%LOCALAPPDATA%\JobRadar\secrets\dossier_feed_token.txt`).
3. In Dossier → **Settings → Job search → Job Radar India**, paste the new token into **Feed bearer token** and click **Test connection**.

## Diagnostics

```powershell
.\.venv\Scripts\job-radar.exe dossier status
.\.venv\Scripts\job-radar.exe dossier test
```
