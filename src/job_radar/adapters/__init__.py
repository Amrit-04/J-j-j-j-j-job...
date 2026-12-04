"""Source adapters package."""

from job_radar.adapters.ashby import AshbyAdapter
from job_radar.adapters.base import DiscoveryResult, SourceAdapter
from job_radar.adapters.email_alerts import EmailAlertAdapter
from job_radar.adapters.greenhouse import GreenhouseAdapter
from job_radar.adapters.http_client import HttpFetchError, SafeHttpClient
from job_radar.adapters.jsonld import JsonLdAdapter, extract_job_postings_from_html
from job_radar.adapters.lever import LeverAdapter
from job_radar.adapters.rss import RssFeedAdapter, parse_feed_items

__all__ = [
    "AshbyAdapter",
    "DiscoveryResult",
    "EmailAlertAdapter",
    "GreenhouseAdapter",
    "HttpFetchError",
    "JsonLdAdapter",
    "LeverAdapter",
    "RssFeedAdapter",
    "SafeHttpClient",
    "SourceAdapter",
    "extract_job_postings_from_html",
    "parse_feed_items",
]
