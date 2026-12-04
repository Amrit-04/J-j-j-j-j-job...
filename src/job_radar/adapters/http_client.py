"""Shared resilient HTTP client with manual SSRF-safe redirects and DNS-pinned connections."""

from __future__ import annotations

import asyncio
import random
import time
import typing
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpcore
import httpx
from httpcore._backends.anyio import AnyIOBackend

from job_radar.config import HttpConfig
from job_radar.security.url_safety import (
    DnsResolver,
    resolve_and_validate_host,
    validate_remote_https_url,
)

_SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "cookie"}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class HttpFetchError(RuntimeError):
    """Raised when a remote HTTP fetch fails after bounded retries or violates safety checks."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class HttpResponseData:
    status_code: int
    not_modified: bool
    content_type: str
    text: str
    etag: str | None = None
    last_modified: str | None = None
    final_url: str | None = None


class PinnedPublicNetworkBackend(httpcore.AsyncNetworkBackend):
    """Connect-time DNS validation and IP pinning preventing DNS rebinding while preserving TLS SNI."""

    def __init__(
        self,
        *,
        allow_private: bool = False,
        dns_resolver: DnsResolver | None = None,
        inner: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._inner = inner or AnyIOBackend()
        self._allow_private = allow_private
        self._dns_resolver = dns_resolver

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if self._allow_private:
            return await self._inner.connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

        pinned_ips = resolve_and_validate_host(host, port, resolver=self._dns_resolver)
        last_exc: Exception | None = None
        for ip in pinned_ips:
            try:
                return await self._inner.connect_tcp(
                    ip,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_exc = exc
        raise last_exc or OSError(f"Failed to connect to validated address for {host!r}")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise ValueError("Unix domain sockets are prohibited for remote job fetches.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _PinnedPublicTransport(httpx.AsyncHTTPTransport):
    """HTTPX AsyncHTTPTransport wired to PinnedPublicNetworkBackend."""

    def __init__(
        self,
        *,
        allow_private: bool = False,
        dns_resolver: DnsResolver | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        super().__init__(verify=True, trust_env=False)
        ssl_context = httpx.create_ssl_context(verify=True, trust_env=False)
        backend = PinnedPublicNetworkBackend(
            allow_private=allow_private,
            dns_resolver=dns_resolver,
        )
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=20,
            max_keepalive_connections=10,
            keepalive_expiry=5.0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=backend,
        )


def _origin_of(url: str) -> tuple[str, str, int]:
    p = urlparse(url)
    scheme = p.scheme.lower()
    host = (p.hostname or "").lower().rstrip(".")
    port = p.port or (443 if scheme == "https" else 80)
    return scheme, host, port


class SafeHttpClient:
    """Async HTTP client enforcing manual redirect validation, DNS pinning, timeouts, and size caps."""

    def __init__(
        self,
        config: HttpConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_private_urls: bool = False,
        dns_resolver: DnsResolver | None = None,
        max_redirects: int = 5,
    ) -> None:
        self.config = config or HttpConfig()
        self.allow_private_urls = allow_private_urls
        self.max_redirects = max_redirects
        self._dns_resolver = dns_resolver
        self._has_custom_transport = transport is not None
        self._semaphore = asyncio.Semaphore(self.config.max_concurrency)
        self._domain_last_req: dict[str, float] = {}
        self._domain_locks: dict[str, asyncio.Lock] = {}

        effective_transport = transport or _PinnedPublicTransport(
            allow_private=allow_private_urls,
            dns_resolver=dns_resolver,
            timeout_seconds=self.config.timeout_seconds,
        )
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.config.timeout_seconds),
            follow_redirects=False,
            headers={"User-Agent": self.config.user_agent},
            transport=effective_transport,
        )

    async def __aenter__(self) -> SafeHttpClient:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    def _get_domain_lock(self, domain: str) -> asyncio.Lock:
        lock = self._domain_locks.get(domain)
        if lock is None:
            lock = asyncio.Lock()
            self._domain_locks[domain] = lock
        return lock

    async def _pace_domain(self, domain: str) -> None:
        gap = self.config.min_domain_gap_seconds
        if gap <= 0:
            return
        async with self._get_domain_lock(domain):
            now = time.monotonic()
            last = self._domain_last_req.get(domain, 0.0)
            wait = last + gap - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._domain_last_req[domain] = time.monotonic()

    def _validate_hop(self, url: str) -> str:
        validated = validate_remote_https_url(url, allow_private=self.allow_private_urls)
        if not self.allow_private_urls and (
            self._dns_resolver is not None or not self._has_custom_transport
        ):
            parsed = urlparse(validated)
            port = parsed.port or 443
            resolve_and_validate_host(
                parsed.hostname or "",
                port,
                resolver=self._dns_resolver,
            )
        return validated

    async def _get_with_manual_redirects(
        self,
        start_url: str,
        headers: dict[str, str],
    ) -> tuple[httpx.Response, str]:
        current_url = self._validate_hop(start_url)
        start_origin = _origin_of(current_url)
        visited: set[str] = {current_url}

        for redirect_count in range(self.max_redirects + 1):
            hop_origin = _origin_of(current_url)
            hop_headers = dict(headers)
            if hop_origin != start_origin:
                for key in list(hop_headers):
                    if key.lower() in _SENSITIVE_HEADERS:
                        hop_headers.pop(key, None)

            domain = hop_origin[1]
            async with self._semaphore:
                await self._pace_domain(domain)
                resp = await self._client.get(current_url, headers=hop_headers)

            if resp.status_code not in _REDIRECT_STATUSES:
                return resp, current_url

            location = resp.headers.get("location")
            if not location:
                raise HttpFetchError(
                    f"Redirect HTTP {resp.status_code} missing Location header",
                    status_code=resp.status_code,
                )
            if redirect_count >= self.max_redirects:
                raise HttpFetchError(
                    f"Exceeded maximum redirects ({self.max_redirects})",
                    status_code=resp.status_code,
                )

            candidate_url = urljoin(current_url, location.strip())
            # Reject HTTPS -> HTTP downgrade or unsafe redirect targets BEFORE connecting
            validated_next = self._validate_hop(candidate_url)
            if validated_next in visited:
                raise HttpFetchError("Redirect loop detected", status_code=resp.status_code)
            visited.add(validated_next)
            current_url = validated_next

        raise HttpFetchError(f"Exceeded maximum redirects ({self.max_redirects})")

    async def get_text(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        expected_types: tuple[str, ...] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> HttpResponseData:
        validated_url = self._validate_hop(url)
        domain = (urlparse(validated_url).hostname or "").lower()

        headers: dict[str, str] = dict(extra_headers or {})
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        last_exc: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            try:
                resp, final_url = await self._get_with_manual_redirects(validated_url, headers)

                if resp.status_code == 304:
                    return HttpResponseData(
                        status_code=304,
                        not_modified=True,
                        content_type=resp.headers.get("content-type", ""),
                        text="",
                        etag=resp.headers.get("etag") or etag,
                        last_modified=resp.headers.get("last-modified") or last_modified,
                        final_url=final_url,
                    )

                if resp.status_code in (429, 500, 502, 503, 504):
                    if attempt < self.config.max_retries:
                        backoff = self.config.retry_base_seconds * (2**attempt) + random.uniform(0.0, 0.35)
                        await asyncio.sleep(backoff)
                        continue
                    raise HttpFetchError(
                        f"HTTP {resp.status_code} from {domain}",
                        status_code=resp.status_code,
                    )

                if resp.status_code >= 400:
                    raise HttpFetchError(
                        f"HTTP {resp.status_code} from {domain}",
                        status_code=resp.status_code,
                    )

                content_len_hdr = resp.headers.get("content-length")
                if (
                    content_len_hdr
                    and content_len_hdr.isdigit()
                    and int(content_len_hdr) > self.config.max_response_bytes
                ):
                    raise HttpFetchError(
                        f"Response exceeded max size ({content_len_hdr} bytes)",
                        status_code=resp.status_code,
                    )

                raw_bytes = resp.content
                if len(raw_bytes) > self.config.max_response_bytes:
                    raise HttpFetchError(
                        f"Response body exceeded max size ({len(raw_bytes)} bytes)",
                        status_code=resp.status_code,
                    )

                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if expected_types and ctype and not any(t in ctype for t in expected_types):
                    raise HttpFetchError(
                        f"Unexpected content-type {ctype!r} from {domain}",
                        status_code=resp.status_code,
                    )

                return HttpResponseData(
                    status_code=resp.status_code,
                    not_modified=False,
                    content_type=ctype,
                    text=resp.text,
                    etag=resp.headers.get("etag"),
                    last_modified=resp.headers.get("last-modified"),
                    final_url=final_url,
                )
            except (HttpFetchError, ValueError):
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    backoff = self.config.retry_base_seconds * (2**attempt) + random.uniform(0.0, 0.35)
                    await asyncio.sleep(backoff)
                    continue
                raise HttpFetchError(f"Network error for {domain}: {exc}") from exc

        raise HttpFetchError(f"Failed to fetch {domain}: {last_exc}")
