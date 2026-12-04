"""Integration tests for FastAPI dashboard, save/dismiss/restore controls, and CLI."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from job_radar.cli import app as cli_app
from job_radar.config import load_profiles
from job_radar.dashboard import create_dashboard_app
from job_radar.database import JobRepository, init_db, open_connection
from job_radar.models.job import NormalizedJob
from job_radar.normalizers import normalize_job
from job_radar.scoring import score_and_classify_job


def _seed(db_path: Path) -> int:
    resolved = init_db(db_path)
    conn = open_connection(resolved)
    profiles = load_profiles()
    try:
        repo = JobRepository(conn)
        j = score_and_classify_job(
            normalize_job(
                NormalizedJob(
                    external_id="dash-1",
                    source="lever",
                    company="Meesho",
                    title="Software Development Engineer",
                    location="Bengaluru, Karnataka",
                    description_html="<p>Java, Go, Kafka, MySQL, Distributed Systems.</p>",
                    application_url="https://jobs.lever.co/meesho/dash-1",
                )
            ),
            profiles,
        )
        jid, _ = repo.upsert_job(j, source_key="lever:meesho", scan_id=None)
        return jid
    finally:
        conn.close()


def test_dashboard_screens_and_controls(tmp_path: Path) -> None:
    db_path = tmp_path / "dash.db"
    jid = _seed(db_path)
    app = create_dashboard_app(db_path=db_path)
    client = TestClient(app)

    assert client.get("/health").status_code == 200

    overview = client.get("/")
    assert overview.status_code == 200
    assert "Overview" in overview.text
    assert "Meesho" in overview.text

    jobs = client.get("/jobs", params={"category": "sde", "city": "Bengaluru"})
    assert jobs.status_code == 200
    assert "Software Development Engineer" in jobs.text

    detail = client.get(f"/jobs/{jid}")
    assert detail.status_code == 200
    assert "Distributed Systems" in detail.text

    # Save -> appears on /saved
    assert client.post(f"/jobs/{jid}/save", data={"next_url": "/saved"}, follow_redirects=False).status_code == 303
    saved = client.get("/saved")
    assert "Software Development Engineer" in saved.text

    # Dismiss -> removed from /jobs, appears in dismissed section, then Restore
    client.post(f"/jobs/{jid}/dismiss", data={"next_url": "/jobs"}, follow_redirects=False)
    assert "Software Development Engineer" not in client.get("/jobs").text
    client.post(f"/jobs/{jid}/restore", data={"next_url": "/saved"}, follow_redirects=False)
    assert "Software Development Engineer" in client.get("/jobs").text

    # Dossier setup screen & API controls
    d_page = client.get("/dossier-setup")
    assert d_page.status_code == 200
    assert "Dossier Integration" in d_page.text
    assert client.post("/api/dossier/generate-config").json()["ok"] is True
    assert client.get("/api/dossier/download-config").status_code == 200

    # Exports
    assert client.get("/api/export/csv").status_code == 200
    assert client.get("/api/export/json").status_code == 200
    assert client.get("/api/export/rss").status_code == 200
    assert client.get("/api/export/atom").status_code == 200


def test_cli_status_sources_dossier_and_export(tmp_path: Path) -> None:
    runner = CliRunner()
    assert runner.invoke(cli_app, ["status"]).exit_code == 0
    assert runner.invoke(cli_app, ["sources"]).exit_code == 0
    assert runner.invoke(cli_app, ["dossier", "config"]).exit_code == 0
    assert runner.invoke(cli_app, ["dossier", "status"]).exit_code == 0
    for fmt in ("csv", "json", "rss", "atom"):
        out_file = tmp_path / f"out.{fmt}"
        res = runner.invoke(cli_app, ["export", "--format", fmt, "--output", str(out_file)])
        assert res.exit_code == 0
        assert out_file.exists()
