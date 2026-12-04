"""Tests for CSV/JSON/RSS/Atom exports, Dossier RSS feed, HTTPS TLS, bearer auth, and GUID stability."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import socket
import ssl
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import uvicorn
from fastapi.testclient import TestClient

from job_radar.config import load_profiles
from job_radar.database import JobRepository, init_db, open_connection
from job_radar.dossier import (
    build_dossier_portal_config,
    create_dossier_feed_app,
    write_dossier_portal_config,
)
from job_radar.exports import export_atom, export_csv, export_json, export_rss
from job_radar.models.job import NormalizedJob
from job_radar.normalizers import normalize_job
from job_radar.scoring import score_and_classify_job
from job_radar.security.certs import ensure_local_certificates
from job_radar.security.tokens import ensure_dossier_token, rotate_dossier_token


def _seed_sample_jobs(db_path: Path) -> None:
    resolved = init_db(db_path)
    conn = open_connection(resolved)
    profiles = load_profiles()
    try:
        repo = JobRepository(conn)
        j1 = score_and_classify_job(
            normalize_job(
                NormalizedJob(
                    external_id="g-1",
                    source="greenhouse",
                    company="Groww",
                    title="Backend Engineer",
                    location="Bengaluru, India",
                    description_html="<p>Build Go &amp; Kafka microservices with PostgreSQL.</p>",
                    application_url="https://boards.greenhouse.io/groww/jobs/1",
                )
            ),
            profiles,
        )
        j2 = score_and_classify_job(
            normalize_job(
                NormalizedJob(
                    external_id="a-2",
                    source="ashby",
                    company="Sarvam AI",
                    title="AI/ML Engineer",
                    location="Remote - India",
                    description_html="<p>PyTorch, LLM, and RAG agents.</p>",
                    application_url="https://jobs.ashbyhq.com/sarvam/2",
                )
            ),
            profiles,
        )
        j3 = score_and_classify_job(
            normalize_job(
                NormalizedJob(
                    external_id="us-3",
                    source="greenhouse",
                    company="US Corp",
                    title="Backend Engineer",
                    location="San Francisco, CA, USA",
                    description_html="<p>US only role.</p>",
                    application_url="https://boards.greenhouse.io/uscorp/3",
                )
            ),
            profiles,
        )
        for j in (j1, j2, j3):
            repo.upsert_job(j, source_key=f"{j.source}:test", scan_id=None)
    finally:
        conn.close()


def test_csv_json_rss_atom_exports(tmp_path: Path) -> None:
    db_path = tmp_path / "exp.db"
    _seed_sample_jobs(db_path)
    conn = open_connection(db_path)
    try:
        jobs = JobRepository(conn).query_jobs(india_only=True)
    finally:
        conn.close()

    assert len(jobs) == 2

    # CSV
    csv_text = export_csv(jobs)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) == 2
    assert {r["company"] for r in rows} == {"Groww", "Sarvam AI"}

    # JSON
    parsed_json = json.loads(export_json(jobs))
    assert parsed_json["count"] == 2
    assert len(parsed_json["jobs"]) == 2

    # RSS 2.0
    rss_root = ET.fromstring(export_rss(jobs))
    assert rss_root.tag == "rss"
    items = rss_root.findall("./channel/item")
    assert len(items) == 2

    # Atom
    atom_root = ET.fromstring(export_atom(jobs))
    assert atom_root.tag.endswith("feed")


def test_dossier_portal_config_structure_and_no_secret_leak(tmp_path: Path) -> None:
    token = ensure_dossier_token()
    cfg_path = write_dossier_portal_config(tmp_path / "dossier-job-radar.json")
    raw_text = cfg_path.read_text(encoding="utf-8")
    assert token not in raw_text  # Secret never written into portable JSON config

    data = build_dossier_portal_config()
    assert data["format"] == 1
    assert data["id"] == "JOB_RADAR"
    assert data["kind"] == "feed"
    assert data["countries"] == ["in"]
    assert data["search"]["url"] == "{base}/dossier/feed.xml"
    assert data["search"]["headers"]["Authorization"] == "Bearer {fields.token}"
    assert any(f["type"] == "server" for f in data["fields"])
    assert any(f["type"] == "secret" for f in data["fields"])


def test_dossier_feed_auth_filtering_and_guid_stability(tmp_path: Path) -> None:
    db_path = tmp_path / "dossier.db"
    _seed_sample_jobs(db_path)
    token = ensure_dossier_token()
    app = create_dossier_feed_app(db_path=db_path)
    client = TestClient(app)

    # Unauthorized requests rejected
    assert client.get("/dossier/feed.xml").status_code == 401
    assert client.get("/dossier/feed.xml", headers={"Authorization": "Bearer wrong"}).status_code == 401

    # Query-aware India filtering
    r1 = client.get(
        "/dossier/feed.xml",
        params={"country": "in", "keywords": "Backend"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r1.status_code == 200
    assert "application/rss+xml" in r1.headers["content-type"]
    root1 = ET.fromstring(r1.text)
    items1 = root1.findall("./channel/item")
    assert len(items1) == 1
    assert items1[0].findtext("title") == "Backend Engineer"
    guid1 = items1[0].findtext("guid")
    assert guid1 and guid1.startswith("job-radar:")

    # Repeated search returns exact same GUID for duplicate prevention
    r2 = client.get(
        "/dossier/feed.xml",
        params={"country": "in"},
        headers={"Authorization": f"Bearer {token}"},
    )
    root2 = ET.fromstring(r2.text)
    guids2 = {it.findtext("guid") for it in root2.findall("./channel/item")}
    assert len(guids2) == 2
    assert guid1 in guids2

    # RemoteOnly filter
    r3 = client.get(
        "/dossier/feed.xml",
        params={"country": "in", "remoteOnly": "true"},
        headers={"Authorization": f"Bearer {token}"},
    )
    root3 = ET.fromstring(r3.text)
    items3 = root3.findall("./channel/item")
    assert len(items3) == 1
    assert items3[0].findtext("title") == "AI/ML Engineer"

    # Token rotation invalidates old token immediately
    new_token = rotate_dossier_token()
    assert new_token != token
    assert client.get("/dossier/feed.xml", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert client.get("/dossier/feed.xml", headers={"Authorization": f"Bearer {new_token}"}).status_code == 200


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_real_https_tls_dossier_feed_connection(tmp_path: Path) -> None:
    db_path = tmp_path / "tls.db"
    _seed_sample_jobs(db_path)
    token = ensure_dossier_token()
    cert_status = ensure_local_certificates(extra_hosts=["host.docker.internal"])
    port = _free_port()

    app = create_dossier_feed_app(db_path=db_path)
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        ssl_certfile=cert_status.server_cert_path,
        ssl_keyfile=cert_status.server_key_path,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    thread = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    thread.start()

    try:
        # Wait briefly for TLS socket readiness
        base = f"https://127.0.0.1:{port}"
        ssl_ctx = ssl.create_default_context(cafile=cert_status.ca_cert_path)
        ready = False
        for _ in range(40):
            try:
                with httpx.Client(verify=ssl_ctx, timeout=1.0) as c:
                    resp = c.get(f"{base}/dossier/health")
                    if resp.status_code == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.1)
        assert ready, "HTTPS server failed to become ready"

        with httpx.Client(verify=ssl_ctx, timeout=5.0) as client:
            unauth = client.get(f"{base}/dossier/feed.xml", params={"country": "in"})
            assert unauth.status_code == 401

            ok_resp = client.get(
                f"{base}/dossier/feed.xml",
                params={"country": "in"},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert ok_resp.status_code == 200
            root = ET.fromstring(ok_resp.text)
            assert len(root.findall("./channel/item")) == 2
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
