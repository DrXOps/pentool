"""Unit tests: tui/screens/target/screen.py — crawl flows, tech detect, AI endpoints.

TargetScreen is mounted in a tiny Textual host (no PentoolApp, no project DB).
The SpiderAPI, TechDetector and AI boundaries are replaced by fakes/mocks, so
no network, no subprocess and no real crawl is started.
"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from textual.app import App
from textual.widgets import Tree

from pentool.core.event_bus import EventBus, override_event_bus
from pentool.tui.screens.target import screen as target_module
from pentool.tui.screens.target.screen import TargetScreen


class _FakeNode:
    def __init__(self, path: str = "/", methods: set[str] | None = None, host: str = "example.com") -> None:
        self.path = path
        self.methods = set(methods) if methods is not None else {"GET"}
        self.request_count = 1
        self.in_scope = True
        self.source = ""
        self.host = host
        self.last_seen = None


class _FakeSitemap:
    def __init__(self, api: "_FakeTargetApi") -> None:
        self._api = api
        self._scope_hosts: set[str] = set()
        self._scope_wildcards: set[str] = set()

    def get_hosts(self) -> list[str]:
        return list(self._api.tree.keys())

    def is_in_scope(self, host: str) -> bool:
        return host in self._scope_hosts

    def get_tree(self) -> dict:
        return self._api.tree


class _FakeTargetApi:
    def __init__(self, *, tree: dict | None = None, is_loaded: bool = True) -> None:
        self.tree: dict = tree if tree is not None else {}
        self.paths: dict[str, list[_FakeNode]] = {}
        self.is_loaded = is_loaded
        self.sitemap = _FakeSitemap(self)
        self.saved = 0
        self.loaded = 0
        self.save_error: Exception | None = None
        self.added: list[tuple[object, bool]] = []
        self.add_error: Exception | None = None
        self.paths_error: Exception | None = None

    async def save(self) -> None:
        self.saved += 1
        if self.save_error is not None:
            raise self.save_error

    async def load(self) -> None:
        self.loaded += 1

    def get_hosts(self) -> list[str]:
        return list(self.tree.keys())

    def get_tree(self) -> dict:
        return self.tree

    def get_paths(self, host: str) -> list[_FakeNode]:
        if self.paths_error is not None:
            raise self.paths_error
        return self.paths.get(host, [])

    def set_in_scope(self, host: str, value: bool) -> None:
        if value:
            self.sitemap._scope_hosts.add(host)
        else:
            self.sitemap._scope_hosts.discard(host)

    def add_request(self, req: object, count: bool = True) -> None:
        if self.add_error is not None:
            raise self.add_error
        self.added.append((req, count))


class _TargetHost(App[None]):
    def __init__(self, shared_api: _FakeTargetApi | None = None) -> None:
        super().__init__()
        self.shared_api = shared_api
        self.pushed: list[tuple] = []
        self.posted: list[object] = []
        self.crawl_started = 0
        self.crawl_finished = 0
        self.db_path = ""

    def compose(self):
        yield TargetScreen(id="screen-target")

    def _sitemap_api_for_project(self):
        return self.shared_api

    def push_screen(self, screen, callback=None, **kwargs) -> None:
        self.pushed.append((screen, callback))

    def post_message(self, message) -> bool:
        self.posted.append(message)
        return super().post_message(message)

    def spider_crawl_started(self) -> None:
        self.crawl_started += 1

    def spider_crawl_finished(self) -> None:
        self.crawl_finished += 1


@asynccontextmanager
async def _mounted(api: _FakeTargetApi):
    host = _TargetHost(shared_api=api)
    with override_event_bus(EventBus()):
        async with host.run_test() as pilot:
            await pilot.pause()
            screen = host.query_one(TargetScreen)
            yield host, screen, pilot


def _unwrap(name: str):
    return inspect.unwrap(getattr(TargetScreen, name))


class TestCrawlActions:
    @pytest.mark.asyncio
    async def test_crawl_scope_uses_scope_or_all_hosts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(
            tree={
                "in.example": [_FakeNode("/")],
                "out.example": [_FakeNode("/", host="out.example")],
            }
        )
        api.sitemap._scope_hosts = {"in.example"}
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            crawl = MagicMock()
            screen._maybe_crawl_hosts = crawl  # type: ignore[method-assign]

            screen.action_crawl_scope()
            assert crawl.call_args.args[0] == ["in.example"]

            api.sitemap._scope_hosts = set()
            screen.action_crawl_scope()
            assert crawl.call_args.args[0] == ["in.example", "out.example"]

            api.tree = {}
            crawl.reset_mock()
            screen.action_crawl_scope()
            crawl.assert_not_called()
            assert notify.call_args.args[0] == "No hosts to crawl — Site Map is empty"
            assert notify.call_args.kwargs.get("severity") == "warning"

    @pytest.mark.asyncio
    async def test_crawl_selected_host_requires_selection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            crawl = MagicMock()
            screen._maybe_crawl_hosts = crawl  # type: ignore[method-assign]

            screen.action_crawl_selected_host()
            crawl.assert_not_called()
            assert notify.call_args.args[0] == "Select a host in the tree first"
            assert notify.call_args.kwargs.get("severity") == "warning"

            screen._selected_host = "example.com"
            screen.action_crawl_selected_host()
            crawl.assert_called_once_with(["example.com"])


class TestMaybeCrawlAndRecrawlDialog:
    @pytest.mark.asyncio
    async def test_cached_hosts_ask_for_recrawl_confirmation(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            from pentool.api.spider_api import SpiderAPI

            has_cached = MagicMock(return_value=True)
            monkeypatch.setattr(SpiderAPI, "has_cached_result", has_cached)
            ask = MagicMock()
            screen._ask_recrawl = ask  # type: ignore[method-assign]
            worker = MagicMock()
            screen._crawl_hosts_worker = worker  # type: ignore[method-assign]

            screen._maybe_crawl_hosts(["example.com"])
            has_cached.assert_called_once_with("https://example.com")
            ask.assert_called_once_with(["example.com"])
            worker.assert_not_called()

            ask.reset_mock()
            has_cached.return_value = False
            screen._maybe_crawl_hosts(["https://explicit.example/path"])
            ask.assert_not_called()
            worker.assert_called_once_with(["https://explicit.example/path"])

    @pytest.mark.asyncio
    async def test_ask_recrawl_dialog_callback_only_recrawls_on_confirm(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            worker = MagicMock()
            screen._crawl_hosts_worker = worker  # type: ignore[method-assign]

            screen._ask_recrawl(["example.com"])
            dialog, callback = host.pushed[-1]
            assert type(dialog).__name__ == "RecrawlDialog"
            callback(None)
            callback("skip")
            worker.assert_not_called()
            callback("recrawl")
            worker.assert_called_once_with(["example.com"])

            screen._ask_recrawl([])
            assert host.pushed[-1][0]._host == "unknown"


class _FakeSpiderResult:
    def __init__(self, pages=None, endpoints=None, js_files=None, errors=None) -> None:
        self.pages = pages if pages is not None else ["p1", "p2"]
        self.endpoints = endpoints if endpoints is not None else ["e1"]
        self.js_files = js_files if js_files is not None else []
        self.errors = errors if errors is not None else []


class TestCrawlHostsWorker:
    @pytest.mark.asyncio
    async def test_crawl_worker_feeds_pages_and_reports_summary(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        calls: list[tuple] = []

        class _FakeSpider:
            def __init__(self, config=None) -> None:
                calls.append(("init", config))

            async def crawl(self, url, db_path=None, on_page=None):
                calls.append(("crawl", url, db_path))
                if on_page is not None:
                    on_page(url + "/found")
                return _FakeSpiderResult()

        monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", _FakeSpider)
        monkeypatch.setattr("pentool.api.spider_api.SpiderConfig", MagicMock(return_value="cfg"))

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            after = MagicMock()
            screen.call_after_refresh = after  # type: ignore[method-assign]

            await _unwrap("_crawl_hosts_worker")(screen, ["example.com"])

            assert ("crawl", "https://example.com", "") in calls
            assert host.crawl_started == 1
            assert host.crawl_finished == 1
            added_req = api.added[-1][0]
            assert added_req.url == "https://example.com/found"
            assert api.added[-1][1] is False
            assert api.saved == 1
            assert after.call_count >= 2
            messages = [call.args[0] for call in notify.call_args_list]
            assert messages[0] == "Crawling 1 host…"
            assert messages[-1] == "Crawl done: 2 page(s), 1 endpoint(s), 0 file(s) across 1 host(s)"

    @pytest.mark.asyncio
    async def test_crawl_worker_continues_after_host_error_and_reports_errors(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        api = _FakeTargetApi(tree={"bad.example": [_FakeNode("/")], "good.example": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)

        class _FakeSpider:
            def __init__(self, config=None) -> None:
                pass

            async def crawl(self, url, db_path=None, on_page=None):
                if "bad.example" in url:
                    raise RuntimeError("dns failure")
                return _FakeSpiderResult(pages=[], endpoints=[], js_files=["a.js"], errors=["parse warning"])

        monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", _FakeSpider)
        monkeypatch.setattr("pentool.api.spider_api.SpiderConfig", MagicMock())

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            screen.call_after_refresh = MagicMock()  # type: ignore[method-assign]

            await _unwrap("_crawl_hosts_worker")(screen, ["bad.example", "good.example"])

            messages = [call.args[0] for call in notify.call_args_list]
            assert messages[0] == "Crawling 2 hosts…"
            assert messages[-1] == "Crawl done: 0 page(s), 0 endpoint(s), 1 file(s) across 2 host(s), 2 error(s)"
            assert host.crawl_finished == 1
            assert any("crawl failed for" in str(c) for c in log.exception.call_args_list)

    @pytest.mark.asyncio
    async def test_crawl_worker_ai_endpoints_and_error_tolerance(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)

        class _FakeSpider:
            def __init__(self, config=None) -> None:
                pass

            async def crawl(self, url, db_path=None, on_page=None):
                if on_page is not None:
                    on_page("https://example.com/page")
                return _FakeSpiderResult(pages=["p"], endpoints=[], js_files=[], errors=[])

        monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", _FakeSpider)
        monkeypatch.setattr("pentool.api.spider_api.SpiderConfig", MagicMock())

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            screen.call_after_refresh = MagicMock()  # type: ignore[method-assign]
            screen._use_ai = True
            ai = AsyncMock(return_value=3)
            screen._ai_suggest_endpoints = ai  # type: ignore[method-assign]

            await _unwrap("_crawl_hosts_worker")(screen, ["example.com"])

            ai.assert_awaited_once()
            messages = [call.args[0] for call in notify.call_args_list]
            assert "AI endpoints added: 3" in messages

            # AI returned nothing -> no extra toast
            notify.reset_mock()
            screen._ai_suggest_endpoints = AsyncMock(return_value=0)  # type: ignore[method-assign]
            await _unwrap("_crawl_hosts_worker")(screen, ["example.com"])
            assert not any("AI endpoints added" in call.args[0] for call in notify.call_args_list)

            # indicator/save/callback failures are logged, crawl still finishes
            log.reset_mock()
            monkeypatch.setattr(host, "spider_crawl_started", MagicMock(side_effect=RuntimeError("no indicator")))
            monkeypatch.setattr(host, "spider_crawl_finished", MagicMock(side_effect=RuntimeError("no finish")))
            api.save_error = RuntimeError("disk full")
            api.add_error = RuntimeError("map locked")
            redraw_calls = {"n": 0}

            def flaky_after(*args, **kwargs):
                redraw_calls["n"] += 1
                if redraw_calls["n"] == 1:
                    raise RuntimeError("no redraw")

            screen.call_after_refresh = flaky_after  # type: ignore[method-assign]
            screen._use_ai = False

            await _unwrap("_crawl_hosts_worker")(screen, ["example.com"])

            assert any("spider indicator not started" in str(c) for c in log.exception.call_args_list)
            assert any("spider indicator not finished" in str(c) for c in log.exception.call_args_list)
            assert any("save failed" in str(c) for c in log.exception.call_args_list)
            assert any("lazy add failed" in str(c) for c in log.exception.call_args_list)
            assert any("tree refresh not scheduled" in str(c) for c in log.exception.call_args_list)
            api.save_error = None
            api.add_error = None

    @pytest.mark.asyncio
    async def test_crawl_worker_cancellation_reraises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        class _CancellingSpider:
            def __init__(self, config=None) -> None:
                pass

            async def crawl(self, url, db_path=None, on_page=None):
                raise asyncio.CancelledError()

        monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", _CancellingSpider)
        monkeypatch.setattr("pentool.api.spider_api.SpiderConfig", MagicMock())

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            screen.notify_user = MagicMock()  # type: ignore[method-assign]

            with pytest.raises(asyncio.CancelledError):
                await _unwrap("_crawl_hosts_worker")(screen, ["example.com"])

            assert host.crawl_finished == 1


class TestAutoDetectTech:
    @pytest.mark.asyncio
    async def test_auto_detect_tech_success_variants(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={})
        detect = AsyncMock(return_value={"language": "PHP", "framework": "Laravel"})
        monkeypatch.setattr("pentool.services.tech_detector.detect_tech", detect)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            update = MagicMock()
            screen._update_tech_node = update  # type: ignore[method-assign]

            await screen._auto_detect_tech("example.com")
            detect.assert_awaited_once_with("https://example.com")
            assert notify.call_args.args[0] == "🔍 example.com: PHP | Laravel"
            update.assert_called_once_with("example.com", {"language": "PHP", "framework": "Laravel"})

            detect.reset_mock()
            update.reset_mock()
            profile = {"language": "PHP", "cms": "WordPress"}
            detect.return_value = profile
            await screen._auto_detect_tech("https://explicit.example/app")
            detect.assert_awaited_once_with("https://explicit.example/app")
            assert notify.call_args.args[0] == "🔍 https://explicit.example/app: PHP | WordPress / WordPress"
            update.assert_called_once_with("https://explicit.example/app", profile)

            detect.return_value = {"language": "Unknown"}
            await screen._auto_detect_tech("example.com")
            assert notify.call_args.args[0] == "🔍 example.com: Unknown / ?"

    @pytest.mark.asyncio
    async def test_auto_detect_tech_no_profile_and_error_paths(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={})
        detect = AsyncMock(return_value=None)
        monkeypatch.setattr("pentool.services.tech_detector.detect_tech", detect)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]

            await screen._auto_detect_tech("example.com")
            assert notify.call_args.args[0] == "⚠️ TechDetect for example.com: no profile returned"

            detect.return_value = {"language": None, "framework": None, "cms": None, "server": None, "waf": None}
            await screen._auto_detect_tech("example.com")
            assert notify.call_args.args[0] == "⚠️ TechDetect for example.com: empty profile (no headers matched)"

            detect.side_effect = RuntimeError("network down")
            await screen._auto_detect_tech("example.com")
            assert notify.call_args.args[0] == "⚠️ TechDetect error for example.com: network down"
            assert log.error.called

    @pytest.mark.asyncio
    async def test_auto_detect_tech_refreshes_tree_leaf(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        detect = AsyncMock(return_value={"language": "PHP"})
        monkeypatch.setattr("pentool.services.tech_detector.detect_tech", detect)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            screen.notify_user = MagicMock()  # type: ignore[method-assign]
            tree = screen.query_one("#site-tree", Tree)
            host_node = next(
                node
                for node in tree.root.children
                if isinstance(node.data, dict) and node.data.get("host") == "example.com"
            )

            def _tech_labels() -> list[str]:
                return [
                    str(c.label)
                    for c in host_node.children
                    if isinstance(c.data, dict) and c.data.get("type") == "tech"
                ]

            await screen._auto_detect_tech("example.com")
            assert _tech_labels() == ["PHP"]

            detect.return_value = {"language": "Ruby"}
            await screen._auto_detect_tech("example.com")
            assert _tech_labels() == ["Ruby"], "tech re-detection must replace the old leaf, not stack a second one"


class _FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


class _FakeSession:
    def __init__(
        self,
        *,
        head_raises: set[str] | None = None,
        get_raises: set[str] | None = None,
        statuses: dict[str, tuple[int, int]] | None = None,
    ) -> None:
        self.head_raises = head_raises or set()
        self.get_raises = get_raises or set()
        self.statuses = statuses or {}
        self.head_calls: list[str] = []
        self.get_calls: list[str] = []

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    def head(self, url: str, ssl: bool = False):
        self.head_calls.append(url)
        if url in self.head_raises:
            raise RuntimeError("HEAD unsupported")
        head_status, _get_status = self.statuses.get(url, (503, 500))
        return _FakeResponse(head_status)

    def get(self, url: str, ssl: bool = False):
        self.get_calls.append(url)
        if url in self.get_raises:
            raise RuntimeError("GET failed")
        _head_status, get_status = self.statuses.get(url, (503, 500))
        return _FakeResponse(get_status)


class TestAiSuggestEndpoints:
    @pytest.mark.asyncio
    async def test_returns_zero_when_ai_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        from pentool.core import config as config_mod
        from pentool.services import ai as ai_pkg

        cfg = SimpleNamespace(ai_enabled=False)
        monkeypatch.setattr(config_mod, "get_config", lambda: cfg)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            monkeypatch.setattr(ai_pkg, "get_active_backend", lambda: None)
            monkeypatch.setattr(ai_pkg, "get_ai", lambda cfg: None)
            assert await screen._ai_suggest_endpoints(api, "https://example.com/") == 0

            backend = MagicMock()
            start = AsyncMock(return_value=False)
            monkeypatch.setattr(ai_pkg, "get_ai", lambda cfg: backend)
            monkeypatch.setattr(ai_pkg, "start_ai", start)
            assert await screen._ai_suggest_endpoints(api, "https://example.com/") == 0
            start.assert_awaited_once()

            monkeypatch.setattr(ai_pkg, "start_ai", AsyncMock(return_value=True))
            monkeypatch.setattr(ai_pkg, "get_active_backend", lambda: None)
            assert await screen._ai_suggest_endpoints(api, "https://example.com/") == 0

            # outer exception path -> warning and 0
            log = MagicMock()
            monkeypatch.setattr(target_module, "logger", log)
            monkeypatch.setattr(config_mod, "get_config", MagicMock(side_effect=RuntimeError("config broken")))
            assert await screen._ai_suggest_endpoints(api, "https://example.com/") == 0
            assert log.warning.called

    @pytest.mark.asyncio
    async def test_returns_zero_when_suggestions_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        api.paths["example.com"] = [_FakeNode("/"), _FakeNode("/known")]
        from pentool.core import config as config_mod
        from pentool.services import ai as ai_pkg

        backend = MagicMock()
        monkeypatch.setattr(config_mod, "get_config", lambda: SimpleNamespace(ai_enabled=False))
        monkeypatch.setattr(ai_pkg, "get_active_backend", lambda: backend)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        monkeypatch.setattr("pentool.services.tech_detector.get_cached_tech", lambda url: None)
        monkeypatch.setattr("pentool.services.tech_detector.detect_tech", AsyncMock(return_value=None))
        suggest = AsyncMock(return_value=[])
        monkeypatch.setattr("pentool.services.ai_endpoints.suggest_endpoints", suggest)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            assert await screen._ai_suggest_endpoints(api, "https://example.com/") == 0
            suggest.assert_awaited_once()
            kwargs = suggest.await_args.kwargs
            assert kwargs["known_urls"] == {"https://example.com/known"}
            assert kwargs["known_links"] == ["https://example.com/known"]
            assert kwargs["tech"] == ""
            assert callable(kwargs["on_raw"])

    @pytest.mark.asyncio
    async def test_suggestions_are_validated_and_added(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(
            tree={"example.com": [_FakeNode("/")], "broken.example": [_FakeNode("/", host="broken.example")]}
        )
        api.paths["example.com"] = [_FakeNode("/"), _FakeNode("/known")]
        from pentool.core import config as config_mod
        from pentool.services import ai as ai_pkg

        backend = MagicMock()
        monkeypatch.setattr(config_mod, "get_config", lambda: SimpleNamespace(ai_enabled=False))
        monkeypatch.setattr(ai_pkg, "get_active_backend", lambda: backend)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        monkeypatch.setattr("pentool.services.tech_detector.get_cached_tech", lambda url: {"spa": True})
        detect = AsyncMock(return_value=SimpleNamespace(to_context_dict=lambda: {"language": "PHP"}))
        monkeypatch.setattr("pentool.services.tech_detector.detect_tech", detect)
        items = [
            {"method": "get", "path": "/ok"},
            {"method": "post", "path": "admin"},
            {"method": "GET", "path": "/bad"},
            {"method": "GET", "path": "/geterr"},
            {"method": "GET", "path": "/addfail"},
        ]
        suggest = AsyncMock(return_value=items)
        monkeypatch.setattr("pentool.services.ai_endpoints.suggest_endpoints", suggest)
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr(target_module, "merge_headers", MagicMock(return_value={"X-Test": "1"}))

        session = _FakeSession(
            head_raises={"https://example.com/admin"},
            get_raises={"https://example.com/geterr"},
            statuses={
                "https://example.com/ok": (200, 200),
                "https://example.com/admin": (500, 200),
                "https://example.com/bad": (503, 500),
                "https://example.com/geterr": (503, 500),
                "https://example.com/addfail": (500, 200),
            },
        )
        session_factory = MagicMock(return_value=session)
        monkeypatch.setattr("aiohttp.ClientSession", session_factory)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            real_get_paths = api.get_paths

            def get_paths(host: str):
                if host == "broken.example":
                    raise RuntimeError("paths unreadable")
                return real_get_paths(host)

            api.get_paths = get_paths  # type: ignore[method-assign]

            added = await screen._ai_suggest_endpoints(api, "https://example.com")

            assert added == 3
            detect.assert_awaited_once_with("https://example.com", js_render=True)
            assert suggest.await_args.kwargs["tech"] == str({"language": "PHP"})
            assert session_factory.call_args.kwargs["headers"] == {"X-Test": "1"}
            added_urls = [(req.method, req.url, count) for req, count in api.added]
            assert ("GET", "https://example.com/ok", False) in added_urls
            assert ("POST", "https://example.com/admin", False) in added_urls
            assert ("GET", "https://example.com/addfail", False) in added_urls
            assert all("/bad" not in url and "/geterr" not in url for _m, url, _c in added_urls)
            assert any("paths for" in str(c) and "not read for AI context" in str(c) for c in log.debug.call_args_list)
            assert any("HEAD probe failed" in str(c) for c in log.debug.call_args_list)
            assert any("GET probe failed" in str(c) for c in log.debug.call_args_list)

            # on_raw callback logs only empty-item dict results
            on_raw = suggest.await_args.kwargs["on_raw"]
            log.info.reset_mock()
            on_raw({"items": [], "raw": "raw text"})
            on_raw({"items": [{"path": "/x"}]})
            on_raw("plain string")
            assert log.info.call_count == 2
            first_call, second_call = log.info.call_args_list
            assert first_call.args[1] == "https://example.com"
            assert first_call.args[2] == 0
            assert first_call.args[3].startswith("RAW:")
            assert second_call.args[2] == 1
            assert second_call.args[3] == ""

            # add_request failure is logged and the endpoint is not counted
            api.add_error = RuntimeError("map locked")
            log.debug.reset_mock()
            added = await screen._ai_suggest_endpoints(api, "https://example.com")
            assert added == 0
            assert any("not added" in str(c) for c in log.debug.call_args_list)
