"""Unit tests for the app proxy feed module (QUALITY-PLAN Q5).

Drives `app_proxy_feed` through fake host objects (no Textual App required): proxy
request events, sitemap feed, screen resolution cache, Repeater/browser visit hand-off
and raw capture lookup. Also pins that `PentoolApp` keeps the thin `@on` delegators.
"""

from __future__ import annotations

import inspect
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from pentool.api.proxy_api import InterceptedRequest
from pentool.tui import app_proxy_feed as feed
from pentool.tui.app import PentoolApp
from pentool.tui.messages import SendToTarget
from pentool.utils.parser import ParsedRequest


def _ireq(req_id: str = "r1", method: str = "GET", url: str = "http://example.test/") -> InterceptedRequest:
    return InterceptedRequest(
        id=req_id,
        method=method,
        url=url,
        headers={"Host": "example.test"},
        body="",
        timestamp=datetime.now(timezone.utc),
    )


class _TableScreen:
    def __init__(self) -> None:
        self.rows: list = []
        self.updated: list = []
        self.intercepted: list = []
        self.responses: list = []
        self.loaded = 0

    def add_request_row(self, req) -> None:  # noqa: ANN001
        self.rows.append(req)

    def update_request_row(self, req) -> None:  # noqa: ANN001
        self.updated.append(req)

    def show_intercepted_request(self, req) -> None:  # noqa: ANN001
        self.intercepted.append(req)

    def show_intercept_response(self, req) -> None:  # noqa: ANN001
        self.responses.append(req)

    def load_from_project(self) -> None:
        self.loaded += 1


class _App:
    _SCREEN_RESOLVE_INTERVAL = 2.0

    def __init__(self, screen=None) -> None:  # noqa: ANN001
        self.screen = screen
        self.proxy = SimpleNamespace(is_running=True, intercept_enabled=False)
        self._proxy = self.proxy
        self._pending_done_ids: set[str] = set()
        self._pending_done_lock = threading.Lock()
        self._proxy_service = None
        self.posted: list = []
        self.workers: list[tuple] = []
        self.module_calls: list[str] = []
        self.notices: list[tuple] = []
        self.switched: list[str] = []
        self.after_refresh: list[tuple] = []
        self.added_raw: list[str] = []
        self.added_to_sitemap: list = []
        self.target_added: list = []
        self.scheduled_saves: list = []
        self.ensure_repeater = None
        self.repeater_loaded: list[str] = []
        self._sitemap_api_cache = None
        self._sitemap_db = ""
        self._sitemap_save_timer = None
        self.timers: list = []
        self._proxy_screen = None
        self._target_screen = None

    def _get_proxy_screen(self):  # noqa: ANN202
        return self.screen

    def _get_target_screen(self):  # noqa: ANN202
        return None

    def module_screen(self, module_id: str):  # noqa: ANN202
        self.module_calls.append(module_id)
        return self.screen

    def post_message(self, msg) -> None:  # noqa: ANN001
        self.posted.append(msg)

    def run_worker(self, coro, **kwargs) -> None:  # noqa: ANN001, ANN003
        self.workers.append((coro, kwargs))
        if inspect.iscoroutine(coro):
            coro.close()

    def notify(self, message: str, **kwargs) -> None:  # noqa: ANN003
        self.notices.append((message, kwargs))

    def action_switch_module(self, module_id: str) -> None:
        self.switched.append(module_id)

    def call_after_refresh(self, callback, *args) -> None:  # noqa: ANN001
        self.after_refresh.append((callback, args))

    def _add_raw_to_target(self, raw: str) -> None:
        self.added_raw.append(raw)

    def _add_request_to_sitemap(self, req) -> bool:  # noqa: ANN001
        self.added_to_sitemap.append(req)
        return True

    def _sitemap_api_for_project(self):  # noqa: ANN202
        return None

    def _schedule_sitemap_save(self, api) -> None:  # noqa: ANN001
        self.scheduled_saves.append(api)

    def set_timer(self, delay: float, callback):  # noqa: ANN001, ANN202
        timer = SimpleNamespace(delay=delay, callback=callback, stopped=False)
        self.timers.append(timer)
        return timer

    async def ensure_module_screen(self, module_id: str, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        assert module_id == "repeater"
        return self.ensure_repeater

    def _focus_repeater_editor(self, repeater) -> None:  # noqa: ANN001
        self.focused_repeater = repeater

    async def _visit_url_for_repeater(self, url: str, method: str) -> None:  # noqa: ARG002
        return None

    def _refresh_target_tree(self) -> None:
        self.refreshed_target = True


# ── Proxy request events ─────────────────────────────────────────────────────


def test_proxy_request_added_adds_row_and_shows_intercept() -> None:
    screen = _TableScreen()
    app = _App(screen)
    app.proxy.intercept_enabled = True
    req = _ireq()

    feed.on_proxy_request_added(app, SimpleNamespace(req=req))

    assert screen.rows == [req]
    assert screen.intercepted == [req], "intercept-enabled proxy traffic must reach the Intercept editor"


def test_proxy_request_added_noops_when_proxy_not_running_or_screen_absent() -> None:
    screen = _TableScreen()
    app = _App(screen)
    app.proxy.is_running = False
    feed.on_proxy_request_added(app, SimpleNamespace(req=_ireq()))
    assert screen.rows == [], "stopped proxy traffic must not be painted"

    app2 = _App(None)
    feed.on_proxy_request_added(app2, SimpleNamespace(req=_ireq()))  # no screen: quiet no-op


def test_proxy_request_added_swallows_errors(monkeypatch) -> None:
    class _BrokenScreen:
        def __init__(self) -> None:
            self.attempts: list = []

        def add_request_row(self, req) -> None:  # noqa: ANN001
            self.attempts.append(req)
            raise RuntimeError("row path broken")

    screen = _BrokenScreen()
    app = _App(screen)
    logged: list[str] = []
    monkeypatch.setattr(feed.logger, "exception", lambda message, *a, **k: logged.append(str(message)))
    req = _ireq()

    feed.on_proxy_request_added(app, SimpleNamespace(req=req))  # must not raise

    assert screen.attempts == [req], "the row path must have been attempted once"
    assert logged == ["on_proxy_request_added: row not added"], "the swallowed failure must be logged with a traceback"


def test_proxy_request_done_stores_without_screen_and_posts_sitemap() -> None:
    app = _App(None)
    stored: list = []

    class _Service:
        async def store_request(self, req):  # noqa: ANN001, ANN202
            stored.append(req)
            return 1

    app._proxy_service = _Service()
    req = _ireq("done-1")
    app._pending_done_ids.add("done-1")

    feed.on_proxy_request_done(app, SimpleNamespace(req=req))

    assert "done-1" not in app._pending_done_ids, "completed request id stayed pending"
    assert len(app.workers) == 1 and app.workers[0][1]["exclusive"] is False
    assert app.posted == [], "no screen: the early store return skips the SendToTarget post"


def test_proxy_request_done_updates_screen_and_ignores_non_requests() -> None:
    screen = _TableScreen()
    app = _App(screen)
    app.proxy.intercept_enabled = True
    req = _ireq("done-2")
    app._pending_done_ids.add("done-2")

    feed.on_proxy_request_done(app, SimpleNamespace(req=req))

    assert screen.updated == [req]
    assert screen.responses == [req]
    assert "done-2" not in app._pending_done_ids
    assert len(app.posted) == 1 and isinstance(app.posted[0], SendToTarget)
    assert app.posted[0].req is req

    app2 = _App(screen)
    app2._pending_done_ids.add("bad-1")
    feed.on_proxy_request_done(app2, SimpleNamespace(req=SimpleNamespace(id="bad-1")))
    assert screen.updated == [req], "a non-InterceptedRequest payload must not reach the screen"
    assert "bad-1" not in app2._pending_done_ids


# ── SendToTarget / sitemap feed ──────────────────────────────────────────────


def test_send_to_target_prefers_screen_and_falls_back_to_api() -> None:
    screen = _TableScreen()
    app = _App(screen)
    req = SimpleNamespace(method="GET", url="https://a.example/x", headers={}, body="")

    feed.on_send_to_target(app, SendToTarget(req))  # type: ignore[arg-type]
    assert app.added_to_sitemap == [req], "without Target the SendToTarget fallback feeds the sitemap API"

    app._get_target_screen = lambda: SimpleNamespace(add_request_from_proxy=app.target_added.append)  # type: ignore[method-assign]
    feed.on_send_to_target(app, SendToTarget(req))  # type: ignore[arg-type]
    assert app.target_added == [req]


def test_sitemap_api_is_cached_and_replaced_on_project_switch(monkeypatch) -> None:
    created: list = []

    class _FakeTargetAPI:
        def __init__(self, db_path: str) -> None:
            self.db_path = db_path
            self.closed = 0
            created.append(self)

        async def close(self) -> None:
            self.closed += 1

    monkeypatch.setattr("pentool.api.target_api.TargetAPI", _FakeTargetAPI)
    app = _App()
    app.db_path = ""

    assert feed.sitemap_api_for_project(app) is None, "no project database means no sitemap API"

    app.db_path = "one.db"
    first = feed.sitemap_api_for_project(app)
    assert first is created[0] and first.db_path == "one.db"
    assert feed.sitemap_api_for_project(app) is first, "the same project must reuse the cached API"

    app.db_path = "two.db"
    second = feed.sitemap_api_for_project(app)
    assert second is not first and second.db_path == "two.db"
    assert app.workers and app.workers[0][1]["name"] == "sitemap-close"


def test_add_request_to_sitemap_converts_parsed_request_and_schedules_save() -> None:
    app = _App()
    api = SimpleNamespace(added=[])

    def _add_request(parsed, count=True) -> None:  # noqa: ANN001, ARG001
        api.added.append(parsed)

    api.add_request = _add_request
    app._sitemap_api_for_project = lambda: api  # type: ignore[method-assign]
    req = SimpleNamespace(method="GET", url="https://a.example/x?y=1", headers={"Host": "a.example"}, body="")

    assert feed.add_request_to_sitemap(app, req) is True
    assert len(api.added) == 1 and isinstance(api.added[0], ParsedRequest)
    assert api.added[0].url == "https://a.example/x?y=1"
    assert app.scheduled_saves == [api]

    parsed = ParsedRequest(method="POST", url="https://b.example/", headers={}, body="x")
    assert feed.add_request_to_sitemap(app, parsed) is True
    assert api.added[1] is parsed, "an already-parsed request must be passed through as-is"

    app._sitemap_api_for_project = lambda: None  # type: ignore[method-assign]
    assert feed.add_request_to_sitemap(app, req) is False


def test_add_request_to_sitemap_survives_api_failure() -> None:
    app = _App()

    def _boom(_req) -> None:  # noqa: ANN001
        raise RuntimeError("sitemap broken")

    app._sitemap_api_for_project = lambda: SimpleNamespace(add_request=_boom)  # type: ignore[method-assign]
    req = SimpleNamespace(method="GET", url="https://a.example/", headers={}, body="")
    assert feed.add_request_to_sitemap(app, req) is False  # must not raise


def test_schedule_sitemap_save_arms_one_timer_and_flushes_named_worker() -> None:
    app = _App()
    api = SimpleNamespace(save=lambda: None)

    feed.schedule_sitemap_save(app, api)
    feed.schedule_sitemap_save(app, api)
    assert len(app.timers) == 1, "the debounce timer must be armed once"
    assert app.timers[0].delay == 2.0

    app.timers[0].callback()
    assert app._sitemap_save_timer is None
    assert len(app.workers) == 1
    assert app.workers[0][1]["name"] == "sitemap-save"


def test_add_raw_to_target_routes_to_screen_or_sitemap_fallback() -> None:
    raw = "GET /x HTTP/1.1\r\nHost: a.example\r\n\r\n"
    app = _App()
    app._get_target_screen = lambda: SimpleNamespace(add_request_from_proxy=app.target_added.append)  # type: ignore[method-assign]

    feed.add_raw_to_target(app, raw)
    assert len(app.target_added) == 1 and app.target_added[0].url == "http://a.example/x"

    app2 = _App()
    feed.add_raw_to_target(app2, raw)
    assert len(app2.added_to_sitemap) == 1, "without Target the request must feed the sitemap API"
    assert app2.added_to_sitemap[0].url == "http://a.example/x"

    feed.add_raw_to_target(app2, "not a request")  # malformed raw is contained


# ── Screen resolution cache ──────────────────────────────────────────────────


def test_cached_screen_reuses_hit_and_reresolves_after_interval() -> None:
    screen = _TableScreen()
    app = _App(screen)
    app._SCREEN_RESOLVE_INTERVAL = 0.0

    first = feed.get_cached_screen(app, "proxy", "_proxy_screen")
    second = feed.get_cached_screen(app, "proxy", "_proxy_screen")
    assert first is screen and second is screen
    assert app.module_calls == ["proxy", "proxy"], "zero interval re-resolves each call"

    app2 = _App(None)
    app2._SCREEN_RESOLVE_INTERVAL = 10.0
    assert feed.get_proxy_screen(app2) is None
    assert feed.get_proxy_screen(app2) is None
    assert app2.module_calls == ["proxy"], "None is cached inside the resolve interval"


# ── Repeater / browser visit hand-off ────────────────────────────────────────


@pytest.mark.asyncio
async def test_deliver_to_repeater_loads_tab_and_feeds_target() -> None:
    app = _App()
    repeater = SimpleNamespace(loaded=[])

    def _load(raw: str) -> None:
        repeater.loaded.append(raw)

    repeater.load_request_in_new_tab = _load
    app.ensure_repeater = repeater

    await feed.deliver_to_repeater(app, "GET / HTTP/1.1\r\nHost: a.example\r\n\r\n")

    assert repeater.loaded == ["GET / HTTP/1.1\r\nHost: a.example\r\n\r\n"]
    assert app.switched == ["repeater"]
    assert app.notices and app.notices[-1][0] == "→ Repeater"
    assert app.added_raw == ["GET / HTTP/1.1\r\nHost: a.example\r\n\r\n"]

    app2 = _App()
    app2.ensure_repeater = None
    await feed.deliver_to_repeater(app2, "raw")
    assert any("Repeater is unavailable" in message for message, _kw in app2.notices)


@pytest.mark.asyncio
async def test_on_send_to_repeater_handles_failure_with_error_notification(monkeypatch) -> None:
    app = _App()
    delivered: list = []

    async def _deliver(raw: str) -> None:
        delivered.append(raw)

    app.deliver_to_repeater = _deliver  # type: ignore[method-assign]
    await feed.on_send_to_repeater(app, SimpleNamespace(raw="RAW"))
    assert delivered == ["RAW"]

    async def _boom(_raw: str) -> None:
        raise RuntimeError("no repeater")

    app.deliver_to_repeater = _boom  # type: ignore[method-assign]
    errors: list = []
    monkeypatch.setattr("pentool.core.error_guard.err", lambda exc, ctx, widget, **kw: errors.append((ctx, widget)))
    await feed.on_send_to_repeater(app, SimpleNamespace(raw="RAW"))
    assert errors == [("Send to Repeater", app)]


def test_visit_url_for_repeater_schedules_named_worker() -> None:
    app = _App()
    feed.visit_url_for_repeater(app, "https://a.example/", "POST")
    assert len(app.workers) == 1
    coro, kwargs = app.workers[0]
    assert kwargs["name"] == "visit-for-repeater"
    assert kwargs["group"] == "recon-visit"
    assert app.notices and "Opening https://a.example/" in app.notices[0][0]


@pytest.mark.asyncio
async def test_visit_url_for_repeater_uses_capture_or_plain_get_fallback() -> None:
    app = _App()
    delivered: list[str] = []

    async def _deliver(raw: str) -> None:
        delivered.append(raw)

    async def _visit(url: str, **kwargs) -> str | None:  # noqa: ANN003, ARG001
        return "POST /login HTTP/1.1\r\nHost: a.example\r\n\r\n"

    app.deliver_to_repeater = _deliver  # type: ignore[method-assign]
    app.visit_url_in_project = _visit  # type: ignore[method-assign]

    await feed._visit_url_for_repeater(app, "https://a.example/login", "POST")
    assert delivered[0].startswith("POST /login HTTP/1.1")

    async def _empty(url: str, **kwargs) -> None:  # noqa: ANN003, ARG001
        return None

    app.visit_url_in_project = _empty  # type: ignore[method-assign]
    await feed._visit_url_for_repeater(app, "https://a.example/", "GET")
    assert delivered[1].startswith("GET / HTTP/1.1"), "Repeater must not open with an empty request"
    assert "Host: a.example" in delivered[1]


@pytest.mark.asyncio
async def test_visit_url_in_project_adds_target_fetches_and_returns_capture(monkeypatch) -> None:
    app = _App()
    added: list[ParsedRequest] = []
    fetched: list[list[str]] = []
    captured_urls: list[str] = []

    async def _add_to_target(req: ParsedRequest) -> None:
        added.append(req)

    async def _captured(url: str, **kwargs) -> str:  # noqa: ANN003, ARG001
        captured_urls.append(url)
        return "GET / HTTP/1.1\r\nHost: a.example\r\n\r\n"

    app._proxy = SimpleNamespace(is_running=True)
    app._add_url_to_target_and_flush = _add_to_target  # type: ignore[method-assign]
    app._do_browser_fetch_sync = lambda urls: fetched.append(list(urls)) or True  # type: ignore[method-assign]
    app._captured_raw_request = _captured  # type: ignore[method-assign]
    monkeypatch.setattr("pentool.tui.mixins.auto_scope._force_scope_host", lambda host, _app: None)

    raw = await feed.visit_url_in_project(app, "api.example.com")

    assert raw is not None and raw.startswith("GET / HTTP/1.1")
    assert [req.url for req in added] == ["https://api.example.com"]
    assert fetched == [["https://api.example.com"]]
    assert captured_urls == ["https://api.example.com"]
    assert any(cb.__name__ == "_refresh_target_tree" for cb, _args in app.after_refresh)

    assert await feed.visit_url_in_project(app, "") is None
    app._proxy = None
    assert await feed.visit_url_in_project(app, "api.example.com") is None, "no proxy: nothing to capture"


# ── Captured raw request lookup ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_captured_raw_request_prefers_exact_url_and_ignores_connect() -> None:
    app = _App()

    class _Service:
        def __init__(self) -> None:
            self.full_entry_ids: list[int] = []

        async def get_history(self, offset=0, limit=100, desc=True):  # noqa: ANN001, ARG002
            return [
                {"id": 6, "method": "CONNECT", "url": "https://api.example.com:443"},
                {"id": 5, "method": "GET", "url": "https://api.example.com/other"},
                {"id": 7, "method": "GET", "url": "https://api.example.com/login"},
            ]

        async def get_full_entry(self, row_id: int):  # noqa: ANN202
            self.full_entry_ids.append(row_id)
            return {
                "id": row_id,
                "method": "GET",
                "url": "https://api.example.com/login",
                "request_headers": {"Host": "api.example.com", "X-Real": "1"},
                "request_body": "",
            }

    service = _Service()
    app._proxy_service = service

    raw = await feed.captured_raw_request(app, "https://api.example.com/login")

    assert raw is not None and raw.startswith("GET /login HTTP/1.1")
    assert "Host: api.example.com" in raw
    assert "X-Real: 1" in raw, "captured headers were dropped"
    assert service.full_entry_ids == [7], "the exact URL row must win over another path of the host"


@pytest.mark.asyncio
async def test_captured_raw_request_returns_none_without_service_or_history() -> None:
    app = _App()
    assert await feed.captured_raw_request(app, "https://a.example/") is None

    app._proxy_service = SimpleNamespace(get_history=lambda **kw: None)
    assert await feed.captured_raw_request(app, "https://a.example/", wait_s=0.0) is None
    assert await feed.captured_raw_request(app, "", wait_s=0.0) is None

    class _EmptyService:
        async def get_history(self, **kwargs):  # noqa: ANN003, ANN202
            raise RuntimeError("history unavailable")

    app._proxy_service = _EmptyService()
    assert await feed.captured_raw_request(app, "https://a.example/", wait_s=0.0) is None


# ── App delegates ────────────────────────────────────────────────────────────


def test_app_keeps_thin_on_delegators(monkeypatch) -> None:
    calls: list[tuple] = []
    for name in (
        "on_proxy_request_added",
        "on_proxy_request_done",
        "on_send_to_target",
        "on_send_to_repeater",
        "on_proxy_load_project",
    ):
        monkeypatch.setattr(feed, name, lambda app, msg, _name=name: calls.append((_name, app, msg)))

    app = object.__new__(PentoolApp)
    msg = object()
    PentoolApp.on_proxy_request_added(app, msg)
    PentoolApp.on_proxy_request_done(app, msg)
    PentoolApp.on_send_to_target(app, msg)
    PentoolApp.on_proxy_load_project(app, msg)

    assert [c[0] for c in calls] == [
        "on_proxy_request_added",
        "on_proxy_request_done",
        "on_send_to_target",
        "on_proxy_load_project",
    ]
    for name in (
        "on_proxy_request_added",
        "on_proxy_request_done",
        "on_send_to_target",
        "on_send_to_repeater",
        "on_proxy_load_project",
    ):
        assert name in PentoolApp.__dict__, f"{name} must stay directly on the App class for Textual @on"
    doc = PentoolApp.on_proxy_request_added.__doc__ or ""
    assert "Textual only" in doc and "introspects the direct App class" in doc
