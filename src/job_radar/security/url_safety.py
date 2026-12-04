"""URL validation and canonicalization helpers."""

from __future__ import annotations

import ipaddress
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


def is_safe_http_url(url: str | None) -> bool:
    """Return True if URL uses http or https and has a valid hostname."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def validate_remote_https_url(url: str, *, allow_private: bool = False) -> str:
    """Validate that a remote job-source URL is HTTPS and not targeting private/local addresses."""
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string.")
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Remote source URL must use https:// (got {parsed.scheme!r}).")
    if not parsed.hostname:
        raise ValueError("Remote source URL is missing a hostname.")

    host = parsed.hostname.lower().rstrip(".")
    if not allow_private:
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan")):
            raise ValueError(f"Refusing local hostname {host!r} for remote job source.")
        try:
            ip = ipaddress.ip_address(host)
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
                or ip.is_unspecified
            ):
                raise ValueError(f"Refusing non-public IP address {host!r} for remote job source.")
        except ValueError as exc:
            # Not an IP literal (normal domain name) unless raised above
            if "Refusing non-public IP address" in str(exc):
                raise
    return parsed.geturl()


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
