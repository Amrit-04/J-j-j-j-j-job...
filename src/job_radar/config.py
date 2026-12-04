"""Configuration and path management for Job Radar."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class AppConfig(BaseModel):
    name: str = "Job Radar"
    timezone: str = "Asia/Kolkata"
    startup_min_hour: int = 9
    startup_min_minute: int = 0
    network_check_retries: int = 3
    network_check_delay_seconds: float = 5.0
    network_check_timeout_seconds: float = 3.0
    network_check_host: str = "boards-api.greenhouse.io"
    network_check_port: int = 443
    # Default data dir is %LOCALAPPDATA%\JobRadar unless JOB_RADAR_HOME is set
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8765


class HttpConfig(BaseModel):
    timeout_seconds: float = 20.0
    max_response_bytes: int = 10_485_760
    max_concurrency: int = 4
    min_domain_gap_seconds: float = 0.75
    max_retries: int = 3
    retry_base_seconds: float = 1.0
    user_agent: str = "JobRadar/0.1 (+https://github.com/local/job-radar; personal job discovery)"


class LifecycleConfig(BaseModel):
    potentially_expired_after_missing_scans: int = 2
    expired_after_missing_scans: int = 4


class DossierConfig(BaseModel):
    feed_bind_host: str = "0.0.0.0"
    feed_https_port: int = 8443
    dossier_target_host: str = "host.docker.internal"
    dossier_url: str = "http://localhost:3001"
    portal_id: str = "JOB_RADAR"
    portal_name: str = "Job Radar India"
    portal_version: str = "1.1.0"
    feed_page_size: int = 50
    feed_max_results: int = 2000
    max_feed_items: int = 150


class Settings(BaseModel):
    app: AppConfig = Field(default_factory=AppConfig)
    http: HttpConfig = Field(default_factory=HttpConfig)
    lifecycle: LifecycleConfig = Field(default_factory=LifecycleConfig)
    dossier: DossierConfig = Field(default_factory=DossierConfig)


class ProfileTitles(BaseModel):
    primary: list[str] = Field(default_factory=list)
    secondary: list[str] = Field(default_factory=list)


class ProfileDefinition(BaseModel):
    id: str
    display_name: str
    titles: ProfileTitles = Field(default_factory=ProfileTitles)
    keywords: list[str] = Field(default_factory=list)
    description_signals: list[str] = Field(default_factory=list)


class PreferencesConfig(BaseModel):
    preferred_cities: list[str] = Field(default_factory=list)
    target_experience_min: float = 0.0
    target_experience_max: float = 3.0
    prioritize_entry_level: bool = True


class ProfilesConfig(BaseModel):
    profiles: dict[str, ProfileDefinition]
    preferences: PreferencesConfig = Field(default_factory=PreferencesConfig)


class CompanyEntry(BaseModel):
    name: str
    careers_url: str
    ats_provider: str
    board_identifier: str
    country: str = "IN"
    known_hiring_locations: list[str] = Field(default_factory=list)
    remote_eligibility: str = "unknown"
    terms_url: str | None = None
    verification_evidence: str
    date_last_checked: str
    enabled: bool = True
    notes: str | None = None


class CompaniesRegistry(BaseModel):
    version: int = 1
    companies: list[CompanyEntry] = Field(default_factory=list)


def get_project_root() -> Path:
    """Return the repository root directory."""
    env_root = os.environ.get("JOB_RADAR_PROJECT_ROOT")
    if env_root:
        return Path(env_root).resolve()
    return Path(__file__).resolve().parents[2]


def get_config_dir() -> Path:
    """Return the configuration directory containing settings.yaml, profiles.yaml, companies.json."""
    env_cfg = os.environ.get("JOB_RADAR_CONFIG_DIR")
    if env_cfg:
        return Path(env_cfg).resolve()
    return get_project_root() / "config"


def get_data_dir() -> Path:
    """Return the runtime data directory (%LOCALAPPDATA%\\JobRadar or JOB_RADAR_HOME override)."""
    override = os.environ.get("JOB_RADAR_HOME")
    if override:
        base = Path(override).expanduser().resolve()
    else:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            base = Path(local_app_data) / "JobRadar"
        else:
            base = Path.home() / "AppData" / "Local" / "JobRadar"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_db_path() -> Path:
    return get_data_dir() / "job_radar.db"


def get_locks_dir() -> Path:
    p = get_data_dir() / "locks"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_logs_dir() -> Path:
    p = get_data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_certs_dir() -> Path:
    p = get_data_dir() / "certs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_secrets_dir() -> Path:
    p = get_data_dir() / "secrets"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_exports_dir() -> Path:
    env_exp = os.environ.get("JOB_RADAR_EXPORTS_DIR")
    p = Path(env_exp).expanduser().resolve() if env_exp else get_project_root() / "exports"
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_settings(config_dir: Path | None = None) -> Settings:
    cfg_dir = config_dir or get_config_dir()
    path = cfg_dir / "settings.yaml"
    if not path.exists():
        return Settings()
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Settings.model_validate(raw)


def load_profiles(config_dir: Path | None = None) -> ProfilesConfig:
    cfg_dir = config_dir or get_config_dir()
    path = cfg_dir / "profiles.yaml"
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return ProfilesConfig.model_validate(raw)


def load_companies(config_dir: Path | None = None) -> CompaniesRegistry:
    cfg_dir = config_dir or get_config_dir()
    path = cfg_dir / "companies.json"
    if not path.exists():
        return CompaniesRegistry()
    raw: Any = json.loads(path.read_text(encoding="utf-8"))
    return CompaniesRegistry.model_validate(raw)


@lru_cache(maxsize=1)
def cached_settings() -> Settings:
    return load_settings()
