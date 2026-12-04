"""Bearer token generation, storage, rotation, ACL checks, and constant-time validation."""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

from job_radar.config import get_secrets_dir
from job_radar.security.windows_acl import restrict_to_current_user, verify_acl_restricted


class InsecureSecretError(PermissionError):
    """Raised when a secret or private-key file has unexpectedly permissive ACLs."""


def _token_path() -> Path:
    return get_secrets_dir() / "dossier_feed_token.txt"


def get_dossier_token(*, enforce_acl: bool = True) -> str | None:
    """Read the persisted Dossier bearer token, failing safely if ACLs are permissive."""
    env_override = os.environ.get("JOB_RADAR_DOSSIER_TOKEN")
    if env_override:
        return env_override.strip()
    path = _token_path()
    if not path.exists():
        return None
    if enforce_acl:
        ok, reason = verify_acl_restricted(path)
        if not ok:
            raise InsecureSecretError(
                f"Refusing to read Dossier bearer token with insecure permissions: {reason}"
            )
    token = path.read_text(encoding="utf-8").strip()
    return token or None


def ensure_dossier_token() -> str:
    """Return existing Dossier bearer token or generate and persist a new one."""
    existing = get_dossier_token()
    if existing:
        return existing
    return rotate_dossier_token()


def rotate_dossier_token() -> str:
    """Generate and persist a fresh cryptographic bearer token with restricted Windows ACLs."""
    token = secrets.token_urlsafe(32)
    secrets_dir = get_secrets_dir()
    secrets_dir.mkdir(parents=True, exist_ok=True)
    restrict_to_current_user(secrets_dir)

    path = _token_path()
    path.write_text(token + "\n", encoding="utf-8")
    restrict_to_current_user(path)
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
