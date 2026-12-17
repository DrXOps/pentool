"""SpiderAPI — public Spider module interface for TUI and CLI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlparse

from pentool.api.base_api import ExportableAPI
from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
from pentool.core.logging import get_logger
from pentool.modules.spider import (
    DEFAULT_CONCURRENCY,
    DEFAULT_MAX_DEPTH,
    DEFAULT_MAX_PAGES,
    AsyncSpider,
    SpiderEndpoint,
    SpiderForm,
    SpiderResult,
    is_lightpanda_available,
    shutdown_proc_pool,
)
from pentool.utils.auth_headers import extract_auth_headers
from pentool.utils.urls import host_of

logger = get_logger(__name__)


def shutdown_spider_pool() -> None:
    """API-level wrapper so the TUI can shut the Spider CPU pool down without
    importing ``pentool.modules`` directly (architecture layer rule)."""
    shutdown_proc_pool()


def _result_to_payload(result: SpiderResult) -> dict:
    """JSON payload for the crawl cache (no auth headers — they are not stored)."""
    return {
        "base_url": str(getattr(result, "base_url", "") or ""),
        "pages": list(getattr(result, "pages", None) or []),
        "js_files": list(getattr(result, "js_files", None) or []),
        "errors": list(getattr(result, "errors", None) or []),
        "total_requests": int(getattr(result, "total_requests", 0) or 0),
        "forms": [
            {
                "action": str(getattr(form, "action", "") or ""),
                "method": str(getattr(form, "method", "GET") or "GET"),
                "page_url": str(getattr(form, "page_url", "") or ""),
                "fields": [
                    {
                        "name": str(getattr(f, "name", "") or ""),
                        "type": str(getattr(f, "type", "text") or "text"),
                        "value": str(getattr(f, "value", "") or ""),
                    }
                    for f in (getattr(form, "fields", None) or [])
                ],
            }
            for form in (getattr(result, "forms", None) or [])
        ],
        "endpoints": [
            {
                "url": str(getattr(ep, "url", "") or ""),
                "source": str(getattr(ep, "source", "html") or "html"),
                "method": str(getattr(ep, "method", "GET") or "GET"),
                "params": list(getattr(ep, "params", None) or []),
                "body": str(getattr(ep, "body", "") or ""),
                "headers": dict(getattr(ep, "headers", None) or {}),
            }
            for ep in (getattr(result, "endpoints", None) or [])
        ],
    }


def _result_from_payload(payload: dict) -> SpiderResult:
    """Rebuild a `SpiderResult` from the crawl cache payload."""
    from pentool.modules.spider import FormField

    result = SpiderResult(
        base_url=str(payload.get("base_url") or ""),
        pages=[str(page) for page in (payload.get("pages") or [])],
        js_files=[str(js) for js in (payload.get("js_files") or [])],
        errors=[str(error) for error in (payload.get("errors") or [])],
        total_requests=int(payload.get("total_requests") or 0),
    )
    for form_data in payload.get("forms") or []:
        result.forms.append(
            SpiderForm(
                action=str(form_data.get("action") or ""),
                method=str(form_data.get("method") or "GET"),
                page_url=str(form_data.get("page_url") or ""),
                fields=[
                    FormField(
                        name=str(f.get("name") or ""),
                        type=str(f.get("type") or "text"),
                        value=str(f.get("value") or ""),
                    )
                    for f in (form_data.get("fields") or [])
                ],
            )
        )
    for ep_data in payload.get("endpoints") or []:
        result.endpoints.append(
            SpiderEndpoint(
                url=str(ep_data.get("url") or ""),
                source=str(ep_data.get("source") or "html"),
                method=str(ep_data.get("method") or "GET"),
                params=[str(param) for param in (ep_data.get("params") or [])],
                body=str(ep_data.get("body") or ""),
                headers=dict(ep_data.get("headers") or {}),
            )
        )
    return result


# Re-export types — TUI uses them from here
__all__ = [
    "SpiderAPI",
    "SpiderResult",
    "SpiderForm",
    "SpiderEndpoint",
    "SpiderConfig",
    "is_lightpanda_available",
]


@dataclass
class SpiderConfig:
    """Crawler configuration."""

    # Defaults come from the single source (pentool.modules.spider) so the
    # crawl depth/pages/concurrency aren't copy-pasted across modules.
    max_depth: int = DEFAULT_MAX_DEPTH
    max_pages: int = DEFAULT_MAX_PAGES
    concurrency: int = DEFAULT_CONCURRENCY
    timeout: float = 10.0
    user_agent: str = "pentool/1.0"
    respect_scope: bool = True  # stay on the target host/subdomains — don't crawl external links
    js_render: bool = False  # JS rendering via Lightpanda (if installed)


class SpiderAPI(ExportableAPI):
    # Shared cache: last crawl result per host, populated by any module (Target/Scanner).
    # Scanner checks this cache before re-crawling.
    _last_results: dict[str, SpiderResult] = {}

    def __init__(self, config: SpiderConfig | None = None) -> None:
        self._config = config or SpiderConfig()
        self._spider: AsyncSpider | None = None
        self._stop_requested = False

    @classmethod
    def from_params(
        cls,
        max_depth: int = DEFAULT_MAX_DEPTH,
        max_pages: int = DEFAULT_MAX_PAGES,
        concurrency: int = 5,
        timeout: float = 10.0,
        js_render: bool = False,
    ) -> "SpiderAPI":
        """Convenience factory method."""
        return cls(
            SpiderConfig(
                max_depth=max_depth,
                max_pages=max_pages,
                concurrency=concurrency,
                timeout=timeout,
                js_render=js_render,
            )
        )

    async def crawl(
        self,
        url: str,
        on_page: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        extra_headers: dict | None = None,
        db_path: str | None = None,
        use_cache: bool = False,
        cache_max_age: float = 3600.0,
    ) -> SpiderResult:
        self._stop_requested = False
        cfg = self._config

        # A previous crawl of this host in THIS project may still be fresh: the
        # result is cached in the project DB (crawl_cache), so a restart does not
        # force the whole host to be crawled again. Opt-in: callers that want a
        # guaranteed fresh crawl (Target's recrawl dialog) leave it off.
        host = host_of(url)
        if use_cache and db_path and host:
            cached = await self._load_cached_result(db_path, host, cache_max_age)
            if cached is not None:
                logger.info(
                    "SpiderAPI.crawl: %s — reusing the cached crawl (%d pages, %d forms, %d endpoints)",
                    url,
                    len(cached.pages),
                    len(cached.forms),
                    len(cached.endpoints),
                )
                return cached

        # Auto-discover an already-authenticated session for this host from
        # Proxy's HTTP History, so Spider doesn't crawl protected areas
        # "blind" (e.g. DVWA's /vulnerabilities/* redirecting to /login.php
        # for every request without a valid PHPSESSID cookie). This is
        # fully automatic — no manual cookie entry: the user just browses
        # the target through Proxy once, then crawling picks up whatever
        # Cookie/Authorization/etc. header Proxy last captured for that
        # host. Explicit `extra_headers` (e.g. from a Scanner seed request)
        # still wins on key conflicts — this is only a fallback for when
        # nothing more specific was supplied.
        discovered = await self._discover_auth_headers(url, db_path) if db_path else {}
        merged_headers = {**discovered, **(extra_headers or {})}

        self._spider = AsyncSpider(
            max_depth=cfg.max_depth,
            max_pages=cfg.max_pages,
            concurrency=cfg.concurrency,
            respect_scope=cfg.respect_scope,
            js_render=cfg.js_render,
            extra_headers=merged_headers,
        )
        if on_page:
            self._spider.on_page = on_page
        if on_progress:
            self._spider.on_progress = on_progress

        try:
            result = await self._spider.crawl(url)
            # Expose which auth headers (Cookie/Authorization) were actually
            # used so the caller (ScanService) can reuse the same session in
            # its active-scan phase instead of sending unauthenticated probes.
            result.auth_headers = merged_headers
            # Cache result by host — Scanner checks this before re-crawling.
            if host:
                self._last_results[host] = result
            if host and db_path:
                await self._save_cached_result(db_path, host, result)
            logger.info(
                "SpiderAPI.crawl: %s -> %d pages, %d forms, %d endpoints",
                url,
                len(result.pages),
                len(result.forms),
                len(result.endpoints),
            )
            return result
        except Exception as exc:
            logger.warning("SpiderAPI.crawl error for %s: %s", url, exc)
            return SpiderResult(pages=[], forms=[], endpoints=[], js_files=[], errors=[str(exc)])

    def stop(self) -> None:
        """Request crawling to stop."""
        self._stop_requested = True
        if self._spider is not None:
            try:
                self._spider._stop = True
            except Exception:
                pass

    async def _discover_auth_headers(self, url: str, db_path: str) -> dict:
        """Look up Proxy history for auth headers for this host (best-effort, returns {} on failure)."""
        try:
            host = urlparse(url).netloc
            if not host:
                return {}
            # Match Proxy/Target's own scope-matching convention: compare
            # by hostname only, ignoring port (see utils/scope.py — Proxy
            # already strips ports before comparing hosts).
            bare_host = host.split(":")[0]

            from pentool.storage.http_storage import HttpStorage

            storage = HttpStorage()
            try:
                await storage.init_db(db_path)
                rows = await storage.get_metadata_batch(
                    limit=1,
                    filters=FilterSpec(
                        predicates=[
                            FilterPredicate("hosts", FilterOp.IN, [bare_host]),
                        ]
                    ),
                    order_by="id",
                    desc=True,
                )
                if not rows:
                    return {}
                entry = await storage.get_full_entry(rows[0]["id"])
            finally:
                await storage.close()

            if not entry:
                return {}
            headers = entry.get("request_headers") or {}
            found = extract_auth_headers(headers)
            if found:
                logger.info(
                    "SpiderAPI: auto-discovered %d auth header(s) for %s from Proxy History",
                    len(found),
                    bare_host,
                )
            return found
        except Exception as exc:
            logger.debug("SpiderAPI._discover_auth_headers: %s", exc)
            return {}

    async def _load_cached_result(self, db_path: str, host: str, max_age: float):
        """Read a fresh crawl result for *host* from the project DB (or None)."""
        from pentool.storage.crawl_cache import CrawlCache

        cache = CrawlCache(db_path=db_path)
        try:
            payload = await cache.load_payload(host, max_age_seconds=max_age)
        except Exception:  # noqa: BLE001 — a cache miss must not break a crawl
            logger.warning("SpiderAPI: crawl cache not read for %s", host, exc_info=True)
            return None
        finally:
            try:
                await cache.close()
            except Exception as exc:  # logging-ok: closing the cache handle must not mask the result
                logger.debug("SpiderAPI: crawl cache not closed: %s", exc, exc_info=True)
        if not payload:
            return None
        try:
            return _result_from_payload(payload)
        except Exception:  # noqa: BLE001 — a damaged cache row is a cache miss
            logger.warning("SpiderAPI: cached crawl payload for %s unreadable", host, exc_info=True)
            return None

    async def _save_cached_result(self, db_path: str, host: str, result) -> None:  # noqa: ANN001
        """Persist one crawl result for *host* in the project DB."""
        from pentool.storage.crawl_cache import CrawlCache

        cache = CrawlCache(db_path=db_path)
        try:
            await cache.save_payload(host, _result_to_payload(result))
        except Exception:  # noqa: BLE001 — the crawl itself succeeded
            logger.warning("SpiderAPI: crawl cache not written for %s", host, exc_info=True)
        finally:
            try:
                await cache.close()
            except Exception as exc:  # logging-ok: closing the cache handle must not mask the result
                logger.debug("SpiderAPI: crawl cache not closed: %s", exc, exc_info=True)

    @property
    def config(self) -> SpiderConfig:
        """Current crawler configuration (max_depth, max_pages, concurrency)."""
        return self._config

    @classmethod
    def has_cached_result(cls, url: str) -> bool:
        """True if a crawl result for this URL's host exists in shared cache.

        Used by Scanner to skip re-crawling when Target already crawled.
        """

        host = host_of(url)
        return host in cls._last_results and bool(cls._last_results[host].pages)

    @classmethod
    def get_cached_pages(cls, url: str) -> list[str]:
        """Return cached page URLs for this host, or empty list."""

        host = host_of(url)
        result = cls._last_results.get(host)
        if result:
            return result.pages  # pages is already list[str]
        return []

    def export_project_data(self) -> dict:
        """Spider results are transient — no persistent state to serialize."""
        return {"spider": {}}

    def import_project_data(self, data: dict) -> int:
        """Spider results are not restored between sessions."""
        return 0
