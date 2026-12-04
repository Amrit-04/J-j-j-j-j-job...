# Dossier Integration Guide

Job Radar connects natively to [Dossier](https://github.com/AienTech/dossier) through Dossier's **custom portal RSS feed** mechanism (`kind: "feed"` in `src/lib/portals/format.ts`), without modifying or weakening Dossier's SSRF (`guardedLookup`) protections.

## How It Works

1. **Query-Aware RSS 2.0 Endpoint**: `GET /dossier/feed.xml` accepts Dossier search parameters (`keywords`, `place`, `country`, `postedWithin`, `remoteOnly`) and queries Job Radar's SQLite database directly.
2. **Bearer Token Auth**: Every request to `/dossier/feed.xml` requires `Authorization: Bearer <token>`, stored in `%LOCALAPPDATA%\JobRadar\secrets\dossier_feed_token.txt` and encrypted by Dossier inside its secret field.
3. **Private Network / Docker Compatibility**: Dossier's `portalConfigSchema` supports a `"type": "server"` field. `engine.ts` (`reachOf()`) treats the user-configured `server` hostname (`https://host.docker.internal:8443` for Docker Desktop on Windows, or your laptop's LAN IP/hostname) as `ownHosts` so Dossier can reach Job Radar securely over HTTPS without disabling SSRF protections for third-party portals.
4. **Stable GUID Deduplication**: Each RSS `<item>` uses `<guid isPermaLink="false">job-radar:{canonical_key}</guid>`, ensuring repeated searches in Dossier never create duplicate entries.

## Setup Steps

### Step 1: Generate Certificates, Token & Portal Config

```powershell
.\.venv\Scripts\job-radar.exe dossier config
```

This creates:
- `exports/dossier-job-radar.json` (portable Dossier portal configuration — contains NO secrets)
- `%LOCALAPPDATA%\JobRadar\certs\job-radar-ca.crt` (local Root CA certificate)
- `%LOCALAPPDATA%\JobRadar\certs\job-radar-server.crt` & `.key` (SAN certificate covering `host.docker.internal`, `localhost`, `127.0.0.1`, and local hostname/IPs)
- `%LOCALAPPDATA%\JobRadar\secrets\dossier_feed_token.txt` (cryptographic bearer token)

### Step 2: Trust the Local CA Certificate in Dossier's Runtime

Because Dossier runs inside Docker (`38ae344e-app-1` on Node.js 24), copy `job-radar-ca.crt` into the container (or mount it in `compose.local.yml`) and set `NODE_EXTRA_CA_CERTS`:

```yaml
# Example addition in Dossier's compose.local.yml
services:
  app:
    environment:
      NODE_EXTRA_CA_CERTS: /app/certs/job-radar-ca.crt
    volumes:
      - C:/Users/amrit/AppData/Local/JobRadar/certs/job-radar-ca.crt:/app/certs/job-radar-ca.crt:ro
```

Then restart the Dossier app container (`docker compose up -d app`).

### Step 3: Allow Port 8443 from Docker/Private Network (Windows Firewall)

Keep the Job Radar dashboard (`127.0.0.1:8765`) localhost-only. Only allow TCP `8443` (which serves `/dossier/feed.xml` and `/dossier/health` exclusively):

```powershell
New-NetFirewallRule -DisplayName "JobRadar Dossier Feed (HTTPS 8443)" -Direction Inbound -Protocol TCP -LocalPort 8443 -Profile Private -Action Allow
```

### Step 4: Start Job Radar & Add Portal in Dossier

1. Start Job Radar:
   ```powershell
   .\.venv\Scripts\job-radar.exe dashboard
   ```
2. Open Dossier (`http://localhost:3001`) -> **Settings -> Job search -> Add portal**.
3. Upload `exports/dossier-job-radar.json`.
4. Set **Job Radar HTTPS URL** to `https://host.docker.internal:8443` (default) and paste the **Feed bearer token** from `http://127.0.0.1:8765/dossier-setup` (or `job-radar dossier status`).
5. Click **Test connection** in Dossier.

## Diagnostics

```powershell
.\.venv\Scripts\job-radar.exe dossier status
.\.venv\Scripts\job-radar.exe dossier test
```
