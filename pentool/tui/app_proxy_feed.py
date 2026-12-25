"""Proxy event feed and site-map feed of the Pentool TUI app.

Extracted from `PentoolApp` (QUALITY-PLAN Q5): Textual only introspects the direct
App class for `@on(...)` handlers, so the App keeps thin `@on` delegators and the
bodies live here. Behaviour, log messages and event payloads are unchanged.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from textual.css.query import NoMatches

from pentool.api.proxy_api import InterceptedRequest
from pentool.core.logging import get_logger
from pentool.tui.messages import SendToTarget

logger = get_logger(__name__)


# ── Screen resolution caches ─────────────────────────────────────────────────


def get_proxy_screen(app: Any) -> Any:
    """Cached Proxy screen; re-resolves every interval. None = not mounted."""
    return get_cached_screen(app, "proxy", "_proxy_screen")


def get_target_screen(app: Any) -> Any:
    """Cached Target screen; re-resolves every interval. None = not mounted."""
    return get_cached_screen(app, "target", "_target_screen")


def get_cached_screen(app: Any, module_id: str, cache_attr: str) -> Any:
    _ts_attr = f"_screen_resolve_{cache_attr}"
    _last = getattr(app, _ts_attr, 0.0)
    now = time.monotonic()
    # Cache hit within the interval → reuse without re-querying.
    if now - _last < app._SCREEN_RESOLVE_INTERVAL:
        return getattr(app, cache_attr)
    setattr(app, _ts_attr, now)
    # Lazy screens: the module is usually not mounted, and `module_screen`
    # answers None without raising. Cache that None so we DON'T re-hunt on
    # every request — this is the anti-spam that stops the
    # query_one→NoMatches→log loop under load.
    screen = app.module_screen(module_id)
    setattr(app, cache_attr, screen)
    return screen


# ── Proxy request events ─────────────────────────────────────────────────────


def on_proxy_request_added(app: Any, msg: Any) -> None:
    """Proxy captured a new request → update ProxyScreen."""
    if not (app._proxy and app._proxy.is_running):
        return
    try:
        screen = app._get_proxy_screen()
        if screen is None:
            return  # quiet no-op — screen not mounted; do NOT log each call
        screen.add_request_row(msg.req)
        if app._proxy and app._proxy.intercept_enabled:
            screen.show_intercepted_request(msg.req)  # type: ignore[arg-type]
    except NoMatches as e:
        # The Intercept tab is not in the tree — the screen is still being built.
        # That is expected and must stay quiet: an entry for every proxy
        # request would drown the log.
        logger.debug("on_proxy_request_added: panel not mounted: %s", e)
    except Exception:
        # Anything else here is a defect: the request did not appear in history
        # although the proxy caught it. A traceback is needed, and needed per
        # request — a broken row path is the whole traffic.
        logger.exception("on_proxy_request_added: row not added")


def on_proxy_request_done(app: Any, msg: Any) -> None:
    """Proxy completed a request/response cycle → update the row and SiteMap."""
    # Remove from pending — the next request with this id will pass through again
    req_id = getattr(msg.req, "id", None)
    with app._pending_done_lock:
        app._pending_done_ids.discard(req_id)
    # Guard: msg.req must be InterceptedRequest
    if not isinstance(msg.req, InterceptedRequest):
        logger.warning("on_proxy_request_done: msg.req is %s, skipping", type(msg.req))
        return
    try:
        screen = app._get_proxy_screen()
        if screen is None:
            # Proxy screen is not mounted (Dashboard is open, `--smart` start, or the
            # user is on another module). Storage used to live in the screen, so the
            # traffic was NOT recorded at all — the host with its request and response
            # never reached HTTP history. Store the completed exchange here instead:
            # one row per request/response, same service, no duplicates with the
            # screen path (which writes on capture, not on completion).
            if app._proxy_service is not None:
                app.run_worker(
                    app._proxy_service.store_request(msg.req),
                    exclusive=False,
                    exit_on_error=False,
                )
            return
        screen.update_request_row(msg.req)
        if app._proxy and app._proxy.intercept_enabled:
            screen.show_intercept_response(msg.req)  # type: ignore[arg-type]
    except NoMatches as e:
        # The response panel is not in the tree — the screen is still being
        # built; quiet, as for a new request above.
        logger.debug("on_proxy_request_done: panel not mounted: %s", e)
    except Exception:
        # The row stayed without a status and a response: history shows "—"
        # instead of a code, and there are no other traces of the failure.
        logger.exception("on_proxy_request_done: row not updated")
    # Auto-build SiteMap
    app.post_message(SendToTarget(msg.req))


def on_send_to_target(app: Any, msg: Any) -> None:
    try:
        target = app._get_target_screen()
        if target is None:
            # Target is lazy: the user works in Proxy/Dashboard most of the time, and the
            # site map used to stop growing exactly then (the owner's report). Feed the map
            # through the API instead — TargetScreen reads the same DB on mount.
            app._add_request_to_sitemap(msg.req)
            return
        target.add_request_from_proxy(msg.req)
    except NoMatches as e:
        # The Target tree is not mounted yet — quiet, as above.
        logger.debug("on_send_to_target: tree not mounted: %s", e)
    except Exception:
        # The request did not get into the site tree: the user sees an empty
        # Target with live traffic in Proxy, and there is no other trace.
        logger.exception("on_send_to_target: request not added to sitemap")


def on_proxy_load_project(app: Any, msg: Any) -> None:
    """Reload the ProxyScreen table after loading a project."""
    try:
        screen = app.require_module_screen("proxy")
        screen.load_from_project()
    except NoMatches as e:
        # The Proxy screen is not in the tree — there is nothing to load, the
        # table will be assembled when it mounts.
        logger.debug("on_proxy_load_project: screen not mounted: %s", e)
    except Exception:
        # The table is left over from the previous project: the open project and
        # what Proxy shows are different databases.
        logger.exception("on_proxy_load_project: table not reloaded")


# ── Site map without the Target screen ───────────────────────────────────────


def sitemap_api_for_project(app: Any) -> Any:
    """A `TargetAPI` bound to the open project, independent of the Target screen.

    The site map is part of the project database, not of a widget: keeping one API
    instance lets captured traffic feed it while Target is unmounted (the screen is
    created lazily and reads the same table on mount).
    """
    db = str(getattr(app, "db_path", "") or "")
    if not db:
        return None
    cached = getattr(app, "_sitemap_api_cache", None)
    if cached is not None and getattr(app, "_sitemap_db", "") == db:
        return cached
    if cached is not None:
        try:
            app.run_worker(cached.close(), exclusive=False, exit_on_error=False, name="sitemap-close")
        except Exception:
            logger.warning("sitemap: previous project API not closed", exc_info=True)
    from pentool.api.target_api import TargetAPI

    app._sitemap_api_cache = TargetAPI(db_path=db)
    app._sitemap_db = db
    return app._sitemap_api_cache


def add_request_to_sitemap(app: Any, req: Any) -> bool:
    """Add one captured request to the site map when the Target screen is absent."""
    try:
        api = app._sitemap_api_for_project()
        if api is None:
            return False
        from pentool.utils.parser import ParsedRequest

        parsed = (
            req
            if isinstance(req, ParsedRequest)
            else ParsedRequest(method=req.method, url=req.url, headers=req.headers, body=req.body)
        )
        api.add_request(parsed)
        app._schedule_sitemap_save(api)
        return True
    except Exception:
        # Live traffic but an empty Target tree has no other visible symptom.
        logger.exception("sitemap: captured request not added (Target screen unmounted)")
        return False


def schedule_sitemap_save(app: Any, api: Any) -> None:
    """Persist the map in one debounced batch instead of a write per request."""
    if getattr(app, "_sitemap_save_timer", None) is not None:
        return

    def _flush() -> None:
        app._sitemap_save_timer = None
        current = getattr(app, "_sitemap_api_cache", None)
        target_api = current if current is not None else api
        try:
            app.run_worker(target_api.save(), exclusive=False, exit_on_error=False, name="sitemap-save")
        except Exception:
            logger.exception("sitemap: batch not saved")

    try:
        app._sitemap_save_timer = app.set_timer(2.0, _flush)
    except Exception:
        logger.warning("sitemap: save timer not scheduled", exc_info=True)


def add_raw_to_target(app: Any, raw: str) -> None:
    try:
        from pentool.utils.parser import parse_http_request

        req = parse_http_request(raw)
        target = app._get_target_screen()
        if target is None:
            # Same reason as `on_send_to_target`: the map must grow even when the
            # Target screen is not mounted.
            if req is not None:
                app._add_request_to_sitemap(req)
            return
        target.add_request_from_proxy(req)
    except NoMatches as e:
        logger.debug("_add_raw_to_target: tree not mounted: %s", e)
    except Exception:
        # The raw request was not parsed or did not land in SiteMap: the Target
        # screen lags behind what was actually sent.
        logger.exception("_add_raw_to_target: raw request not added")


# ── Send to Repeater and browser visit feed ──────────────────────────────────


async def on_send_to_repeater(app: Any, msg: Any) -> None:
    try:
        await app.deliver_to_repeater(msg.raw)
    except Exception as exc:
        logger.exception("on_send_to_repeater: Repeater hand-off failed")
        from pentool.core.error_guard import err

        err(exc, "Send to Repeater", app, severity="error")


async def deliver_to_repeater(app: Any, raw: str) -> None:
    """Open a new Repeater tab with `raw`, reveal it and record it in Target."""
    # Get-or-mount: the user may never have opened Repeater in this run,
    # and "Send to Repeater" must still work — that is what the helper is
    # for. The switch right after only reveals it.
    repeater = await app.ensure_module_screen("repeater")
    if repeater is None:
        app.notify("Repeater is unavailable", severity="error")
        return
    repeater.load_request_in_new_tab(raw)
    app.action_switch_module("repeater")
    app.call_after_refresh(app._focus_repeater_editor, repeater)
    app.notify("→ Repeater", severity="information")
    app._add_raw_to_target(raw)


def visit_url_for_repeater(app: Any, url: str, method: str = "GET") -> None:
    """Open a Recon row the way `--url` opens a target, but in THIS project.

    The visit runs in an App worker: the context-menu callback must not wait
    for the browser (it runs on the app message pump), and a screen worker
    would be cancelled if the user switches module mid-fetch. The captured
    request — or a plain GET when nothing was captured — is then sent to
    Repeater; the host is already in Target.
    """
    try:
        app.notify(f"Opening {url} in the browser through the proxy…", timeout=3)
        app.run_worker(
            app._visit_url_for_repeater(url, method),
            name="visit-for-repeater",
            group="recon-visit",
            exclusive=False,
            exit_on_error=False,
        )
    except Exception:
        logger.exception("visit-for-repeater: worker not started for %s", url)


async def _visit_url_for_repeater(app: Any, url: str, method: str) -> None:
    from pentool.utils.parser import ParsedRequest, build_http_request

    raw: str | None = None
    try:
        raw = await app.visit_url_in_project(url)
    except Exception:
        logger.exception("visit-for-repeater: browser visit failed for %s", url)
    if not raw:
        raw = build_http_request(ParsedRequest(method=(method or "GET").upper(), url=url, headers={}))
    try:
        await app.deliver_to_repeater(raw)
    except Exception as exc:
        logger.exception("visit-for-repeater: Repeater hand-off failed")
        from pentool.core.error_guard import err

        err(exc, "Send to Repeater", app, severity="error")


async def visit_url_in_project(app: Any, url: str, *, timeout: float = 140.0) -> str | None:
    """Visit `url` through the built-in browser in the CURRENT project.

    The `--url` capture path without creating/switching a project:
    the URL goes into Target/SiteMap first, the proxy is started if needed,
    Lightpanda fetches the page through it (plain HTTP when the browser is
    not installed), the traffic lands in HTTP History + Target, and the raw
    request of the captured exchange is returned. `None` means nothing was
    captured — the caller decides on a fallback request.
    """
    from pentool.utils.parser import ParsedRequest
    from pentool.utils.urls import host_of, normalize_url

    target_url = normalize_url(url)
    host = host_of(target_url)
    if not host:
        logger.warning("visit: not a URL: %r", url)
        return None

    # Target first: even a slow or failed browser fetch must leave the host in
    # the project tree ("the subdomain is not in Target").
    try:
        await app._add_url_to_target_and_flush(ParsedRequest(method="GET", url=target_url))
    except Exception:
        logger.exception("visit: %s not added to Target", target_url)

    try:
        from pentool.tui.mixins.auto_scope import _force_scope_host

        _force_scope_host(host, app)
    except Exception:
        logger.exception("visit: scope failed for %s", target_url)

    if getattr(app, "_proxy", None) is None:
        logger.warning("visit: no proxy — %s cannot be captured", target_url)
        return None
    try:
        if not app._proxy.is_running:
            app._start_proxy(notify=False)
    except Exception:
        logger.exception("visit: proxy start failed for %s", target_url)

    try:
        loop = asyncio.get_running_loop()
        ok = await asyncio.wait_for(
            loop.run_in_executor(None, app._do_browser_fetch_sync, [target_url]),
            timeout=timeout,
        )
    except Exception:
        logger.warning("visit: browser fetch failed for %s", target_url, exc_info=True)
        ok = False
    if ok:
        try:
            app.call_after_refresh(app._refresh_target_tree)
        except Exception:
            logger.debug("visit: Target refresh not scheduled", exc_info=True)

    raw = await app._captured_raw_request(target_url)
    if raw is None:
        logger.info("visit: no captured request for %s", target_url)
    return raw


async def captured_raw_request(app: Any, url: str, *, wait_s: float = 4.0) -> str | None:
    """Wait for the proxy to store the exchange for `url`; return it as raw HTTP.

    Completion events are delivered to the app after the browser exits, so
    the row may appear a moment later. Exact URL wins over another path of
    the same host; CONNECT tunnels are ignored.
    """
    from urllib.parse import urlparse

    from pentool.utils.parser import ParsedRequest, build_http_request
    from pentool.utils.urls import host_of, normalize_url

    service = getattr(app, "_proxy_service", None)
    if service is None:
        return None
    wanted = normalize_url(url)
    wanted_host = host_of(wanted)
    if not wanted_host:
        return None

    def same_url(candidate: str, reference: str) -> bool:
        try:
            a, b = urlparse(candidate), urlparse(reference)
        except ValueError:
            return False
        return (
            a.scheme.lower(),
            (a.hostname or "").lower(),
            a.port,
            a.path or "/",
            a.query,
        ) == (
            b.scheme.lower(),
            (b.hostname or "").lower(),
            b.port,
            b.path or "/",
            b.query,
        )

    deadline = time.monotonic() + max(wait_s, 0.0)
    chosen: dict | None = None
    while True:
        rows: list[dict] = []
        try:
            rows = await service.get_history(offset=0, limit=100, desc=True)
        except Exception:
            logger.debug("visit: history not read", exc_info=True)
        matches = [
            row
            for row in rows
            if str(row.get("method") or "").upper() != "CONNECT" and host_of(str(row.get("url") or "")) == wanted_host
        ]
        if matches:
            exact = [row for row in matches if same_url(str(row.get("url") or ""), wanted)]
            chosen = (exact or matches)[0]
            break
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.1)
    if chosen is None:
        return None

    try:
        entry = await service.get_full_entry(int(chosen["id"]))
    except Exception:
        logger.debug("visit: full history entry not read", exc_info=True)
        entry = None
    if not entry:
        return None
    headers = entry.get("request_headers") or {}
    if not isinstance(headers, dict):
        headers = {}
    request = ParsedRequest(
        method=str(entry.get("method") or "GET").upper(),
        url=str(entry.get("url") or wanted),
        headers={str(name): str(value) for name, value in headers.items()},
        body=str(entry.get("request_body") or ""),
    )
    return build_http_request(request)
