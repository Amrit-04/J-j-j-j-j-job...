"""Bearer token generation, storage, rotation, and constant-time validation."""

from __future__ import annotations

import contextlib
import hmac
import os
import secrets
from pathlib import Path

from job_radar.config import get_secrets_dir


def _token_path() -> Path:
    return get_secrets_dir() / "dossier_feed_token.txt"


def get_dossier_token() -> str | None:
    """Read the persisted Dossier bearer token, or return None if not generated yet."""
    env_override = os.environ.get("JOB_RADAR_DOSSIER_TOKEN")
    if env_override:
        return env_override.strip()
    path = _token_path()
    if not path.exists():
        return None
    token = path.read_text(encoding="utf-8").strip()
    return token or None


def ensure_dossier_token() -> str:
    """Return existing Dossier bearer token or generate and persist a new one."""
    existing = get_dossier_token()
    if existing:
        return existing
    return rotate_dossier_token()


def rotate_dossier_token() -> str:
    """Generate and persist a fresh cryptographic bearer token for Dossier feed access."""
    token = secrets.token_urlsafe(32)
    path = _token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return token


def verify_bearer_token(authorization_header: str | None) -> bool:
    """Validate an HTTP Authorization: Bearer <token> header using constant-time comparison."""
    expected = get_dossier_token()
    if not expected or not authorization_header:
        return False
    parts = authorization_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    provided = parts[1].strip()
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))
