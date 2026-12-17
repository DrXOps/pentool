"""AI endpoint suggestions — one call, one prompt, deduplicated by the registry.

Three modules used to ask the model for endpoints on their own (Recon, Target,
Scanner's AIWorker) with different prompts and different result parsing, so the
same path could be suggested and probed several times. This service owns the
call and the dedup; the callers own what they do with a new candidate (Recon
verifies it, Target probes HEAD/GET, AIWorker re-crawls and scans).

Dedup is against the project's SiteMap (the single URL registry): a candidate
that is already known as a URL is not returned again.
"""

from __future__ import annotations

from typing import Any, Callable
from urllib.parse import urljoin, urlparse

from pentool.core.logging import get_logger

logger = get_logger(__name__)

#: The one prompt used for endpoint suggestions (see services/ai/prompts.py).
ENDPOINT_PROMPT = "crawl_endpoints"


def parse_candidates(result: Any) -> list[dict]:
    """Normalise an LLM answer into a list of ``{method, path, ...}`` dicts.

    Accepts a bare list, a dict with ``items`` (the MCP wrapper's shape), or a
    list of plain strings (a path only). Anything else yields an empty list.
    """
    if not result:
        return []
    raw_items = result if isinstance(result, list) else result.get("items", []) if isinstance(result, dict) else []
    if not isinstance(raw_items, list):
        return []
    out: list[dict] = []
    for item in raw_items:
        if isinstance(item, str):
            path = item.strip()
            if not path:
                continue
            out.append({"method": "GET", "path": path if path.startswith("/") else f"/{path}"})
            continue
        if not isinstance(item, dict):
            continue
        path = str(item.get("path", "") or "").strip()
        if not path:
            continue
        if not path.startswith("/"):
            path = "/" + path
        candidate = dict(item)
        candidate["path"] = path
        candidate["method"] = str(item.get("method", "GET") or "GET").upper()
        out.append(candidate)
    return out


def _normalise_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path or "/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def dedupe_candidates(
    candidates: list[dict], known_urls: set[str] | list[str] | None = None, base_url: str = ""
) -> list[dict]:
    """Drop candidates whose URL is already known (and duplicates inside the batch)."""
    known: set[str] = set()
    for url in known_urls or ():
        if not url:
            continue
        known.add(_normalise_url(str(url)))
        known.add(str(url))
    out: list[dict] = []
    seen: set[str] = set()
    for candidate in candidates:
        path = candidate.get("path", "")
        full = urljoin(base_url, path) if base_url else path
        key = _normalise_url(full) if str(full).startswith(("http://", "https://")) else str(path)
        if key in seen or key in known:
            continue
        seen.add(key)
        out.append(candidate)
    return out


async def suggest_endpoints(
    backend: Any,
    *,
    url: str,
    tech: str = "",
    known_urls: set[str] | list[str] | None = None,
    known_links: list[str] | None = None,
    on_raw: Callable[[Any], None] | None = None,
) -> list[dict]:
    """Ask the model for endpoints and return only the not-yet-known candidates.

    `backend` is the active AI backend (``generate(prompt, context)``). Any
    failure degrades to an empty list: AI is optional, the scan/crawl continues.
    """
    if backend is None:
        return []
    context: dict[str, Any] = {"url": url}
    if tech:
        context["tech"] = tech
        context["tech_stack"] = tech
    if known_links:
        context["links"] = list(known_links)
    try:
        result = await backend.generate(ENDPOINT_PROMPT, context)
    except Exception as exc:  # noqa: BLE001 — AI is optional for every caller
        logger.warning("ai_endpoints: LLM call failed for %s: %s", url, exc)
        return []
    if on_raw is not None:
        try:
            on_raw(result)
        except Exception as exc:  # noqa: BLE001 — a logging hook must not break the call
            logger.debug("ai_endpoints: raw hook failed: %s", exc)
    candidates = parse_candidates(result)
    return dedupe_candidates(candidates, known_urls, base_url=url)
