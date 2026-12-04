"""HTML sanitization and text extraction for untrusted job descriptions."""

from __future__ import annotations

import html
import re

import bleach
from bs4 import BeautifulSoup

_ALLOWED_TAGS = [
    "a",
    "abbr",
    "b",
    "blockquote",
    "br",
    "code",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "li",
    "ol",
    "p",
    "pre",
    "strong",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
]

_ALLOWED_ATTRS = {
    "a": ["href", "title", "rel"],
}

_ALLOWED_PROTOCOLS = ["http", "https", "mailto"]


def _maybe_unescape_html(raw: str) -> str:
    """Unescape HTML entities when sources like Greenhouse/RSS double-encode markup."""
    stripped = raw.lstrip()
    if stripped.startswith(("&lt;", "&amp;lt;")) or ("&lt;p&gt;" in raw or "&lt;div" in raw):
        unescaped = html.unescape(raw)
        if "&lt;" in unescaped and "<" not in unescaped:
            unescaped = html.unescape(unescaped)
        return unescaped
    return raw


def sanitize_html(raw_html: str | None) -> str | None:
    """Sanitize untrusted HTML before storing or rendering in the dashboard."""
    if not raw_html or not raw_html.strip():
        return None

    prepared = _maybe_unescape_html(raw_html)
    # Remove script/style/iframe blocks completely before bleach strips tags
    soup = BeautifulSoup(prepared, "lxml")
    for tag in soup(["script", "style", "iframe", "object", "embed", "noscript", "svg"]):
        tag.decompose()

    cleaned = bleach.clean(
        str(soup),
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRS,
        protocols=_ALLOWED_PROTOCOLS,
        strip=True,
    )
    # Ensure external links have safe rel attributes
    out_soup = BeautifulSoup(cleaned, "lxml")
    for anchor in out_soup.find_all("a"):
        anchor["rel"] = "noopener noreferrer"
        anchor["target"] = "_blank"
    body = out_soup.body
    result = "".join(str(child) for child in body.contents) if body else cleaned
    return result.strip() or None


def html_to_plain_text(raw_html: str | None) -> str | None:
    """Convert sanitized or raw HTML into clean readable plain text."""
    if not raw_html or not raw_html.strip():
        return None
    prepared = _maybe_unescape_html(raw_html)
    soup = BeautifulSoup(prepared, "lxml")
    for tag in soup(["script", "style", "iframe", "object", "embed", "noscript"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"]):
        block.append("\n")

    text = soup.get_text(" ", strip=False)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    collapsed: list[str] = []
    prev_empty = False
    for line in lines:
        if not line:
            if not prev_empty and collapsed:
                collapsed.append("")
            prev_empty = True
        else:
            collapsed.append(line)
            prev_empty = False
    result = "\n".join(collapsed).strip()
    return result or None
