"""URL validation, DNS resolution safety checks, and canonicalization helpers."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "fbclid",
    "gclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "gh_src",
    "lever-source",
    "ashby_jid",
    "ref",
    "referrer",
}

_LOCAL_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
    ".localdomain",
)

_CGNAT_V4 = ipaddress.ip_network("100.64.0.0/10")

DnsResolver = Callable[..., list[tuple[Any, ...]]]


def is_safe_http_url(url: str | None) -> bool:
    """Return True if URL uses http or https and has a valid hostname."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        _ = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme.lower() in {"http", "https"}
        and bool(parsed.netloc)
        and bool(parsed.hostname)
    )


def is_public_ip(ip_str: str) -> bool:
    """Return True strictly for globally routable public IPv4/IPv6 addresses."""
    cleaned = ip_str.strip().strip("[]")
    # Strip IPv6 zone index if present (e.g. fe80::1%eth0)
    if "%" in cleaned:
        return False
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_V4:
        return False

    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def validate_remote_https_url(url: str, *, allow_private: bool = False) -> str:
    """Validate that a remote job-source URL is safe HTTPS with no credentials or local targets."""
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string.")
    stripped = url.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in stripped):
        raise ValueError("URL contains invalid whitespace or control characters.")

    try:
        parsed = urlparse(stripped)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Malformed URL or port: {exc}") from exc

    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Invalid TCP port {port}.")

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs with embedded username/password credentials are rejected.")

    if parsed.scheme.lower() != "https":
        raise ValueError(f"Remote source URL must use https:// (got {parsed.scheme!r}).")

    if not parsed.hostname:
        raise ValueError("Remote source URL is missing a hostname.")

    host = parsed.hostname.lower().rstrip(".")
    if not host or any(c in host for c in ("/", "\\", "@", ":")):
        # Note: IPv6 literals parsed by urlparse().hostname omit brackets but contain colons.
        try:
            ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError(f"Invalid hostname {host!r}.") from exc

    if not allow_private:
        if host == "localhost" or host.endswith(_LOCAL_HOST_SUFFIXES):
            raise ValueError(f"Refusing local hostname {host!r} for remote job source.")
        try:
            ipaddress.ip_address(host)
            is_ip_literal = True
        except ValueError:
            is_ip_literal = False

        if is_ip_literal and not is_public_ip(host):
            raise ValueError(f"Refusing non-public IP address {host!r} for remote job source.")

    return parsed.geturl()


def resolve_and_validate_host(
    hostname: str,
    port: int = 443,
    *,
    resolver: DnsResolver | None = None,
) -> list[str]:
    """Resolve hostname and require ALL returned addresses to be public. Returns pinned IP list."""
    clean_host = hostname.strip().strip("[]").rstrip(".")
    try:
        ipaddress.ip_address(clean_host)
        if not is_public_ip(clean_host):
            raise ValueError(f"Refusing non-public IP address {clean_host!r}.")
        return [clean_host]
    except ValueError as exc:
        if "Refusing non-public IP address" in str(exc):
            raise

    fn = resolver or socket.getaddrinfo
    try:
        infos = fn(clean_host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"DNS resolution failed for {clean_host!r}: {exc}") from exc

    if not infos:
        raise ValueError(f"DNS resolution returned no addresses for {clean_host!r}.")

    pinned: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        addr = str(sockaddr[0])
        if not is_public_ip(addr):
            raise ValueError(
                f"Refusing {clean_host!r}: DNS resolved to non-public IP address {addr!r}."
            )
        if addr not in seen:
            seen.add(addr)
            pinned.append(addr)

    if not pinned:
        raise ValueError(f"DNS resolution yielded no valid IP addresses for {clean_host!r}.")
    return pinned


def canonicalize_url(url: str | None) -> str | None:
    """Normalize a job URL by removing tracking parameters, fragments, and trailing slashes."""
    if not url or not isinstance(url, str):
        return None
    stripped = url.strip()
    if not is_safe_http_url(stripped):
        return None
    parsed = urlparse(stripped)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if (scheme == "https" and netloc.endswith(":443")) or (
        scheme == "http" and netloc.endswith(":80")
    ):
        netloc = netloc.rsplit(":", 1)[0]

    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    filtered_query.sort()
    query = urlencode(filtered_query)
    return urlunparse((scheme, netloc, path, "", query, ""))
