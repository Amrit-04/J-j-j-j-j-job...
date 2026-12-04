"""Shared resilient HTTP client with HTTPS checks, rate limiting, ETag caching, and retries."""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from job_radar.config import HttpConfig
from job_radar.security.url_safety import validate_remote_https_url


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


class SafeHttpClient:
    """Async HTTP client enforcing timeouts, domain rate limits, retries, and size limits."""

    def __init__(
        self,
        config: HttpConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_private_urls: bool = False,
    ) -> None:
        self.config = config or HttpConfig()
        self.allow_private_urls = allow_private_urls
        self._semaphore = asyncio.Semaphore(self.config.max_concurrency)
        self._domain_last_req: dict[str, float] = {}
        self._domain_locks: dict[str, asyncio.Lock] = {}
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.config.timeout_seconds),
            follow_redirects=True,
            max_redirects=4,
            headers={"User-Agent": self.config.user_agent},
            transport=transport,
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

    async def get_text(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        expected_types: tuple[str, ...] | None = None,
    ) -> HttpResponseData:
        validated_url = validate_remote_https_url(
            url, allow_private=self.allow_private_urls
        )
        domain = (urlparse(validated_url).hostname or "").lower()

        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        last_exc: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            try:
                async with self._semaphore:
                    await self._pace_domain(domain)
                    resp = await self._client.get(validated_url, headers=headers)

                # Validate final URL after redirects too
                validate_remote_https_url(
                    str(resp.url), allow_private=self.allow_private_urls
                )

                if resp.status_code == 304:
                    return HttpResponseData(
                        status_code=304,
                        not_modified=True,
                        content_type=resp.headers.get("content-type", ""),
                        text="",
                        etag=resp.headers.get("etag") or etag,
                        last_modified=resp.headers.get("last-modified") or last_modified,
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
                )
            except HttpFetchError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    backoff = self.config.retry_base_seconds * (2**attempt) + random.uniform(0.0, 0.35)
                    await asyncio.sleep(backoff)
                    continue
                raise HttpFetchError(f"Network error for {domain}: {exc}") from exc

        raise HttpFetchError(f"Failed to fetch {domain}: {last_exc}")
