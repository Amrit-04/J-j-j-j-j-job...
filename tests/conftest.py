"""Shared pytest fixtures isolating runtime data under tmp_path."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_job_radar_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_home = tmp_path / "job_radar_home"
    data_home.mkdir(parents=True, exist_ok=True)
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JOB_RADAR_HOME", str(data_home))
    monkeypatch.setenv("JOB_RADAR_EXPORTS_DIR", str(exports_dir))
    return data_home
