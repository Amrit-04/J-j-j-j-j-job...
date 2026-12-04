"""Dossier connection and schema verification helpers."""

from __future__ import annotations

import ssl
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from job_radar.config import load_settings
from job_radar.security.certs import ensure_local_certificates, get_cert_status
from job_radar.security.tokens import ensure_dossier_token


@dataclass
class DossierTestResult:
    ok: bool
    feed_url: str
    https_ok: bool
    auth_enforced: bool
    auth_succeeded: bool
    rss_valid: bool
    items_returned: int
    guids_unique: bool
    dossier_reachable: bool
    dossier_status: str
    message: str
    sample_titles: list[str]
    total_available: int | None = None


def test_dossier_connection(
    *,
    feed_base_url: str | None = None,
    keywords: str = "",
    place: str = "",
    country: str = "in",
    ca_cert_path: Path | None = None,
) -> DossierTestResult:
    """Test the Job Radar HTTPS feed endpoint with TLS verification and bearer auth."""
    cfg = load_settings()
    token = ensure_dossier_token()
    cert_status = get_cert_status()
    if not cert_status.exists:
        cert_status = ensure_local_certificates(extra_hosts=[cfg.dossier.dossier_target_host])

    ca_path = ca_cert_path or Path(cert_status.ca_cert_path)
    base = (feed_base_url or f"https://127.0.0.1:{cfg.dossier.feed_https_port}").rstrip("/")
    feed_url = f"{base}/dossier/feed.xml"

    https_ok = False
    auth_enforced = False
    auth_succeeded = False
    rss_valid = False
    items_returned = 0
    total_available: int | None = None
    guids_unique = False
    sample_titles: list[str] = []
    dossier_reachable = False
    dossier_status = "not_checked"

    verify_param: ssl.SSLContext | bool = (
        ssl.create_default_context(cafile=str(ca_path))
        if ca_path.exists() and base.startswith("https://")
        else True
    )

    # Check if local Dossier server is reachable
    try:
        with httpx.Client(timeout=3.0) as dclient:
            dr = dclient.get(f"{cfg.dossier.dossier_url.rstrip('/')}/api/health")
            dossier_reachable = dr.status_code < 500
            dossier_status = f"HTTP {dr.status_code}"
    except Exception as exc:
        dossier_status = f"unreachable ({exc})"

    try:
        with httpx.Client(timeout=10.0, verify=verify_param) as client:
            # 1. Verify unauthorized request is rejected
            unauth = client.get(feed_url, params={"country": country})
            https_ok = True
            auth_enforced = unauth.status_code == 401

            # 2. Verify authorized request returns valid RSS 2.0
            params: dict[str, Any] = {"country": country}
            if keywords:
                params["keywords"] = keywords
            if place:
                params["place"] = place

            resp = client.get(
                feed_url,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
            auth_succeeded = resp.status_code == 200
            if not auth_succeeded:
                return DossierTestResult(
                    ok=False,
                    feed_url=feed_url,
                    https_ok=https_ok,
                    auth_enforced=auth_enforced,
                    auth_succeeded=False,
                    rss_valid=False,
                    items_returned=0,
                    guids_unique=False,
                    dossier_reachable=dossier_reachable,
                    dossier_status=dossier_status,
                    message=f"Feed returned HTTP {resp.status_code}",
                    sample_titles=[],
                )

            root = ET.fromstring(resp.text)
            if root.tag == "rss":
                channel = root.find("channel")
                if channel is not None:
                    rss_valid = True
                    total_text = channel.findtext("{https://job-radar.selfhosted.invalid/ns/1.0}total")
                    if total_text and total_text.isdigit():
                        total_available = int(total_text)
                    items = channel.findall("item")
                    items_returned = len(items)
                    guids = [
                        (it.findtext("guid") or "").strip()
                        for it in items
                        if (it.findtext("guid") or "").strip()
                    ]
                    guids_unique = len(guids) == len(set(guids)) and len(guids) == items_returned
                    sample_titles = [
                        (it.findtext("title") or "").strip() for it in items[:5]
                    ]
    except Exception as exc:
        return DossierTestResult(
            ok=False,
            feed_url=feed_url,
            https_ok=https_ok,
            auth_enforced=auth_enforced,
            auth_succeeded=auth_succeeded,
            rss_valid=False,
            items_returned=0,
            guids_unique=False,
            dossier_reachable=dossier_reachable,
            dossier_status=dossier_status,
            message=f"Connection error: {exc}",
            sample_titles=[],
        )

    ok = https_ok and auth_enforced and auth_succeeded and rss_valid and guids_unique
    msg = (
        f"Feed OK ({items_returned} item(s), auth enforced={auth_enforced}, guids unique={guids_unique})"
        if ok
        else "Feed check completed with warnings"
    )
    return DossierTestResult(
        ok=ok,
        feed_url=feed_url,
        https_ok=https_ok,
        auth_enforced=auth_enforced,
        auth_succeeded=auth_succeeded,
        rss_valid=rss_valid,
        items_returned=items_returned,
        guids_unique=guids_unique,
        dossier_reachable=dossier_reachable,
        dossier_status=dossier_status,
        message=msg,
        sample_titles=sample_titles,
        total_available=total_available,
    )
