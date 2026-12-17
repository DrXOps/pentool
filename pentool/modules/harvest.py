"""Candidate extraction shared by the Spider (crawler) and Recon.

Pure text functions (no network): the caller fetches robots.txt / sitemap.xml /
HTML pages / JavaScript and passes the text here. Keeping the rules in one
module is deliberate: the crawler and Recon used to carry two copies of the
same extraction (robots, sitemap, HTML links, JS literals), and the rules had
already started to drift apart.

All functions return paths starting with ``/`` (or absolute URLs where the
caller needs to fetch a file), filtering out non-HTTP schemes and fragment-only
links.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

# href / src / action attributes in HTML.
_URL_ATTR = re.compile(r"""(?:href|src|action)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
# <script src="..."> — the files worth downloading for endpoint strings.
_SCRIPT_SRC = re.compile(r"""<script[^>]+src\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
# Path-like string literals inside JavaScript.
_JS_PATH = re.compile(r"""["'`](/[A-Za-z0-9_\-./~%]{2,120})["'`]""")
# API-looking endpoint patterns inside JavaScript (moved here from the spider).
_JS_API_PATTERNS = [
    re.compile(r'["\'](/api/[^"\'?\s]{1,200})', re.IGNORECASE),
    re.compile(r'["\'](/v\d+/[^"\'?\s]{1,200})', re.IGNORECASE),
    re.compile(r'fetch\s*\(\s*["\']([^"\']{1,200})["\']', re.IGNORECASE),
    re.compile(r'axios\.[a-z]+\s*\(\s*["\']([^"\']{1,200})["\']', re.IGNORECASE),
    re.compile(r'url\s*[:=]\s*["\']([^"\']{4,200})["\']', re.IGNORECASE),
    re.compile(r'endpoint\s*[:=]\s*["\']([^"\']{4,200})["\']', re.IGNORECASE),
    re.compile(r'href\s*=\s*["\']([^"\'#\s]{4,200})["\']', re.IGNORECASE),
    re.compile(r'action\s*=\s*["\']([^"\'#\s]{4,200})["\']', re.IGNORECASE),
    re.compile(r'(?:get|post|put|delete|patch)\s*\(\s*["\']([^"\']{4,200})["\']', re.IGNORECASE),
    re.compile(r'\.open\s*\(\s*["\'][A-Z]+["\']\s*,\s*["\']([^"\']{4,200})["\']', re.IGNORECASE),
]
# robots.txt directives.
_ROBOTS_DIRECTIVE = re.compile(r"""^\s*(disallow|allow|sitemap)\s*:\s*(.+?)\s*$""", re.IGNORECASE)
# sitemap locations.
_SITEMAP_LOC = re.compile(r"""<loc>\s*([^<]+?)\s*</loc>""", re.IGNORECASE)
# sitemap index entries pointing at nested sitemaps.
_NESTED_SITEMAP = re.compile(r"""<sitemap>.*?<loc>\s*([^<]+?)\s*</loc>""", re.IGNORECASE | re.DOTALL)

_SKIP_SCHEMES = ("mailto:", "javascript:", "tel:", "data:", "ftp:", "file:", "ws:", "wss:")


def _clean_path(text: str) -> str:
    text = text.strip()
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    # Collapse duplicate slashes but keep the leading one.
    while "//" in text:
        text = text.replace("//", "/")
    return text


def paths_from_robots(text: str) -> list[str]:
    """Disallow/Allow paths from robots.txt (wildcards and bare ``/`` skipped)."""
    out: list[str] = []
    for line in (text or "").splitlines():
        match = _ROBOTS_DIRECTIVE.match(line)
        if not match:
            continue
        directive = match.group(1).lower()
        if directive != "sitemap":
            value = match.group(2).strip()
            if not value or value == "/" or "*" in value or "$" in value:
                continue
            path = _clean_path(value.split("?", 1)[0])
            if path and path not in out:
                out.append(path)
    return out


def sitemap_urls_from_robots(text: str) -> list[str]:
    """``Sitemap:`` URLs declared in robots.txt."""
    out: list[str] = []
    for line in (text or "").splitlines():
        match = _ROBOTS_DIRECTIVE.match(line)
        if not match or match.group(1).lower() != "sitemap":
            continue
        value = match.group(2).strip()
        if value and value not in out:
            out.append(value)
    return out


def sitemap_entries(text: str) -> list[str]:
    """Every ``<loc>`` value of a sitemap (URLs or relative paths)."""
    out: list[str] = []
    for match in _SITEMAP_LOC.finditer(text or ""):
        loc = match.group(1).strip()
        if loc and loc not in out:
            out.append(loc)
    return out


def nested_sitemap_urls(text: str) -> list[str]:
    """``<loc>`` URLs of nested sitemaps declared inside a sitemap index."""
    out: list[str] = []
    for match in _NESTED_SITEMAP.finditer(text or ""):
        loc = match.group(1).strip()
        if loc and loc not in out:
            out.append(loc)
    return out


def paths_from_sitemap(text: str, host: str) -> list[str]:
    """Paths of the same-host URLs listed in a sitemap."""
    out: list[str] = []
    host = (host or "").lower()
    for loc in sitemap_entries(text):
        parsed = urlparse(loc)
        if parsed.scheme in ("http", "https"):
            if host and (parsed.hostname or "").lower() != host:
                continue
            path = parsed.path or "/"
        elif loc.startswith("/"):
            path = loc.split("?", 1)[0]
        else:
            continue
        path = _clean_path(path)
        if path and path != "/" and path not in out:
            out.append(path)
    return out


def extract_page_links(html: str, page_url: str, host: str) -> list[str]:
    """Local paths referenced by links/forms/scripts on an HTML page."""
    out: list[str] = []
    host = (host or "").lower()
    for match in _URL_ATTR.finditer(html or ""):
        raw = match.group(1).strip()
        if not raw or raw.startswith("#") or raw.lower().startswith(_SKIP_SCHEMES):
            continue
        absolute = urljoin(page_url, raw)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if host and (parsed.hostname or "").lower() != host:
            continue
        path = _clean_path(parsed.path or "/")
        if path and path != "/" and path not in out:
            out.append(path)
    return out


def extract_script_urls(html: str, page_url: str, host: str) -> list[str]:
    """Absolute URLs of ``<script src>`` files on the same host."""
    out: list[str] = []
    host = (host or "").lower()
    for match in _SCRIPT_SRC.finditer(html or ""):
        raw = match.group(1).strip()
        if not raw or raw.lower().startswith(_SKIP_SCHEMES):
            continue
        absolute = urljoin(page_url, raw)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if host and (parsed.hostname or "").lower() != host:
            continue
        if absolute not in out:
            out.append(absolute)
    return out


def extract_js_paths(text: str) -> list[str]:
    """Path-like string literals from JavaScript source."""
    out: list[str] = []
    for match in _JS_PATH.finditer(text or ""):
        path = _clean_path(match.group(1))
        # "//" comments and single-root assets are noise, not endpoints.
        if not path or path == "/" or path.startswith("//"):
            continue
        if path not in out:
            out.append(path)
    return out


def js_endpoint_urls(text: str, base_url: str) -> list[str]:
    """Absolute URLs of API-looking endpoints found in JavaScript source.

    Used by the crawler: patterns cover ``/api/...``, ``fetch(...)``,
    ``axios...(...)``, ``url:``, ``endpoint:``, ``href=``, ``action=``, HTTP
    verb helpers and ``XMLHttpRequest.open``. Deduplicated, fragments removed.
    """
    out: list[str] = []
    seen: set[str] = set()
    parsed_base = urlparse(base_url)
    origin = f"{parsed_base.scheme}://{parsed_base.netloc}"

    for pattern in _JS_API_PATTERNS:
        for match in pattern.finditer(text or ""):
            path = match.group(1).strip()
            if not path or len(path) > 300:
                continue
            if any(char in path for char in (" ", "\n", "\t")):
                continue
            if path.startswith(("http://", "https://")):
                full_url = path
            elif path.startswith("/"):
                full_url = origin + path
            else:
                try:
                    full_url = urljoin(base_url, path)
                except ValueError:
                    continue
            full_url = full_url.split("#")[0]
            if full_url in seen:
                continue
            seen.add(full_url)
            out.append(full_url)
    return out
