"""Regression tests for SSRF protection, manual redirects, DNS pinning, and Windows ACLs."""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

import httpcore
import httpx
import pytest

from job_radar.adapters.http_client import (
    HttpFetchError,
    PinnedPublicNetworkBackend,
    SafeHttpClient,
)
from job_radar.config import HttpConfig
from job_radar.security.certs import ensure_local_certificates
from job_radar.security.tokens import InsecureSecretError, get_dossier_token, rotate_dossier_token
from job_radar.security.url_safety import (
    is_public_ip,
    resolve_and_validate_host,
    validate_remote_https_url,
)
from job_radar.security.windows_acl import verify_acl_restricted


def _public_dns(host, port, family=0, type=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def test_ip_and_url_validation_rejects_unsafe_targets() -> None:
    assert is_public_ip("93.184.216.34") is True
    assert is_public_ip("127.0.0.1") is False
    assert is_public_ip("10.0.0.1") is False
    assert is_public_ip("172.16.0.5") is False
    assert is_public_ip("192.168.1.10") is False
    assert is_public_ip("169.254.169.254") is False
    assert is_public_ip("100.64.0.1") is False
    assert is_public_ip("::1") is False
    assert is_public_ip("fc00::1") is False
    assert is_public_ip("fe80::1") is False
    assert is_public_ip("::ffff:127.0.0.1") is False
    assert is_public_ip("::ffff:192.168.1.1") is False

    for bad_url in [
        "http://boards-api.greenhouse.io/v1/boards/acme/jobs",
        "ftp://boards-api.greenhouse.io/file",
        "https://user:secret@boards-api.greenhouse.io/jobs",
        "https://localhost/jobs",
        "https://internal.local/jobs",
        "https://127.0.0.1/jobs",
        "https://[::1]/jobs",
        "https://[::ffff:127.0.0.1]/jobs",
        "https://example.com:99999/jobs",
        "https:///missing-host",
    ]:
        with pytest.raises(ValueError):
            validate_remote_https_url(bad_url)


def test_dns_validation_rejects_private_and_mixed_addresses() -> None:
    def private_dns(host, port, family=0, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", port))]

    def mixed_dns(host, port, family=0, type=0):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port)),
        ]

    with pytest.raises(ValueError, match="non-public IP"):
        resolve_and_validate_host("evil.example", 443, resolver=private_dns)

    with pytest.raises(ValueError, match="non-public IP"):
        resolve_and_validate_host("rebind.example", 443, resolver=mixed_dns)

    assert resolve_and_validate_host("good.example", 443, resolver=_public_dns) == ["93.184.216.34"]


async def test_pinned_network_backend_connects_to_pinned_ip_and_blocks_rebind() -> None:
    connected_hosts: list[str] = []

    class FakeInnerBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            connected_hosts.append(host)
            raise OSError("stop-after-capture")

        async def sleep(self, seconds: float) -> None:
            return None

    backend = PinnedPublicNetworkBackend(dns_resolver=_public_dns, inner=FakeInnerBackend())
    with pytest.raises(OSError, match="stop-after-capture"):
        await backend.connect_tcp("boards-api.greenhouse.io", 443)
    assert connected_hosts == ["93.184.216.34"]

    # Simulate DNS rebinding to 127.0.0.1 at connect time -> blocked before inner.connect_tcp!
    def rebind_dns(host, port, family=0, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    rebind_backend = PinnedPublicNetworkBackend(dns_resolver=rebind_dns, inner=FakeInnerBackend())
    with pytest.raises(ValueError, match="non-public IP"):
        await rebind_backend.connect_tcp("boards-api.greenhouse.io", 443)
    assert len(connected_hosts) == 1  # Inner socket connect was NEVER invoked


async def test_redirect_ssrf_downgrade_loop_and_credential_stripping() -> None:
    attempted_urls: list[str] = []
    seen_headers: list[dict[str, str]] = []

    def make_handler(redirect_target: str):
        def handler(request: httpx.Request) -> httpx.Response:
            attempted_urls.append(str(request.url))
            seen_headers.append(dict(request.headers))
            if request.url.host == "start.example":
                return httpx.Response(302, headers={"location": redirect_target})
            return httpx.Response(200, text="ok", headers={"content-type": "text/plain"})

        return handler

    # 1. Redirect to 127.0.0.1 rejected before connecting
    attempted_urls.clear()
    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(make_handler("https://127.0.0.1/secret")),
        dns_resolver=_public_dns,
    ) as client:
        with pytest.raises(ValueError, match="non-public IP"):
            await client.get_text("https://start.example/jobs")
    assert attempted_urls == ["https://start.example/jobs"]

    # 2. Redirect to 192.168.1.1 rejected before connecting
    attempted_urls.clear()
    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(make_handler("https://192.168.1.1/admin")),
        dns_resolver=_public_dns,
    ) as client:
        with pytest.raises(ValueError, match="non-public IP"):
            await client.get_text("https://start.example/jobs")
    assert attempted_urls == ["https://start.example/jobs"]

    # 3. HTTPS -> HTTP downgrade rejected
    attempted_urls.clear()
    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(make_handler("http://boards.example/jobs")),
        dns_resolver=_public_dns,
    ) as client:
        with pytest.raises(ValueError, match="https://"):
            await client.get_text("https://start.example/jobs")
    assert attempted_urls == ["https://start.example/jobs"]

    # 4. Redirect loop rejected cleanly
    def loop_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(302, headers={"location": "https://start.example/b"})
        return httpx.Response(302, headers={"location": "https://start.example/a"})

    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(loop_handler),
        dns_resolver=_public_dns,
    ) as client:
        with pytest.raises(HttpFetchError, match="Redirect loop"):
            await client.get_text("https://start.example/a")

    # 5. Sensitive Authorization header stripped on cross-origin redirect
    seen_headers.clear()
    async with SafeHttpClient(
        HttpConfig(min_domain_gap_seconds=0.0, max_retries=0),
        transport=httpx.MockTransport(make_handler("https://other.example/final")),
        dns_resolver=_public_dns,
    ) as client:
        resp = await client.get_text(
            "https://start.example/jobs",
            extra_headers={"Authorization": "Bearer supersecret"},
        )
    assert resp.text == "ok"
    assert seen_headers[0].get("authorization") == "Bearer supersecret"
    assert "authorization" not in seen_headers[1]


def test_secret_and_certificate_acl_hardening(tmp_path: Path) -> None:
    token = rotate_dossier_token()
    assert len(token) >= 32
    assert get_dossier_token() == token

    cert_status = ensure_local_certificates(extra_hosts=["host.docker.internal"])
    assert cert_status.exists is True
    assert cert_status.keys_acl_ok is True

    token_file = Path(cert_status.ca_cert_path).parent.parent / "secrets" / "dossier_feed_token.txt"
    ok, _ = verify_acl_restricted(token_file)
    assert ok is True

    # Granting Everyone access on Windows (or 0o644 on POSIX) must cause get_dossier_token() to fail safely
    if sys.platform == "win32":
        subprocess.run(
            ["icacls", str(token_file), "/grant", "Everyone:(R)"],
            check=True,
            capture_output=True,
        )
    else:
        token_file.chmod(0o644)

    with pytest.raises(InsecureSecretError):
        get_dossier_token()
