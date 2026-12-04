"""Windows ACL restriction and verification for local secrets and TLS private keys."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

_SYSTEM_SID = "S-1-5-18"
_DISALLOWED_PRINCIPALS = (
    "everyone",
    "builtin\\users",
    "nt authority\\authenticated users",
    "authenticated users",
    "users",
    "domain users",
)


@lru_cache(maxsize=1)
def get_current_windows_sid() -> str | None:
    """Resolve the current Windows user's SID dynamically via whoami."""
    if sys.platform != "win32":
        return None
    proc = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    m = re.search(r'"(S-1-[0-9-]+)"', proc.stdout)
    return m.group(1) if m else None


@lru_cache(maxsize=1)
def get_current_windows_account() -> str | None:
    if sys.platform != "win32":
        return None
    proc = subprocess.run(
        ["whoami"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def restrict_to_current_user(path: Path, *, allow_system: bool = True) -> None:
    """Disable ACL inheritance and restrict file/directory access to current user (and optional SYSTEM)."""
    if sys.platform != "win32":
        mode = 0o700 if path.is_dir() else 0o600
        os.chmod(path, mode)
        return

    sid = get_current_windows_sid()
    if not sid:
        raise RuntimeError("Unable to determine current Windows user SID for ACL hardening.")

    perm = "(OI)(CI)(F)" if path.is_dir() else "(F)"
    cmd = [
        "icacls",
        str(path),
        "/inheritance:r",
        "/remove",
        "*S-1-5-32-544",  # BUILTIN\Administrators
        "/remove",
        "*S-1-1-0",  # Everyone
        "/remove",
        "*S-1-5-32-545",  # BUILTIN\Users
        "/remove",
        "*S-1-5-11",  # Authenticated Users
        "/remove",
        "*S-1-3-4",  # OWNER RIGHTS
        "/grant:r",
        f"*{sid}:{perm}",
    ]
    if allow_system:
        cmd.extend(["/grant:r", f"*{_SYSTEM_SID}:{perm}"])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Failed to restrict Windows ACL on {path}: {proc.stderr.strip() or proc.stdout.strip()}"
        )


def verify_acl_restricted(path: Path) -> tuple[bool, str]:
    """Verify that a sensitive file or directory does not allow broad/inherited access."""
    if not path.exists():
        return False, f"Sensitive path does not exist: {path}"

    if sys.platform != "win32":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077 != 0:
            return False, f"Insecure POSIX permissions {oct(mode)} on {path}"
        return True, "POSIX owner-only permissions verified"

    proc = subprocess.run(
        ["icacls", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return False, f"icacls inspection failed on {path}: {proc.stderr.strip()}"

    current_account = (get_current_windows_account() or "").lower()
    current_user_short = current_account.split("\\")[-1] if current_account else ""

    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    ace_lines: list[str] = []
    for ln in lines:
        if "successfully processed" in ln.lower():
            continue
        # First line starts with path followed by first ACE
        if ln.lower().startswith(str(path).lower()):
            rest = ln[len(str(path)) :].strip()
            if rest:
                ace_lines.append(rest)
        else:
            ace_lines.append(ln)

    if not ace_lines:
        return False, f"No ACL entries found for {path}"

    for ace in ace_lines:
        if "(I)" in ace:
            return False, f"Inherited ACL entry present on {path}: {ace}"
        principal = ace.split(":", 1)[0].strip().lower()
        if any(bad == principal or principal.endswith("\\" + bad) for bad in _DISALLOWED_PRINCIPALS):
            return False, f"Permissive principal {principal!r} present on {path}"
        allowed = (
            principal == "nt authority\\system"
            or principal == "system"
            or (current_account and principal == current_account)
            or (current_user_short and principal.endswith("\\" + current_user_short))
        )
        if not allowed:
            return False, f"Unexpected principal {principal!r} in ACL on {path}"

    return True, "Windows ACL restricted to current user/SYSTEM"
