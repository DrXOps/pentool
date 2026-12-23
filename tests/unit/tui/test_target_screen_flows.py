"""Unit tests: tui/screens/target/screen.py — screen flows in a minimal host App.

TargetScreen is mounted in a tiny Textual host (no PentoolApp, no real project
database): the Target API is a recording fake supplied through the host's
``_sitemap_api_for_project`` hook, dialogs/workers are captured through
``push_screen`` / ``run_worker`` overrides, and assertions read the real widgets
(Tree labels, ContentPanel text) plus captured notifications/messages.
"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from textual.app import App
from textual.css.query import NoMatches
from textual.widgets import Tree

from pentool.core.event_bus import EventBus, override_event_bus
from pentool.tui.dialogs.scope_dialog import ScopeConfig
from pentool.tui.messages import SendHostToScanner, SendToRepeater, SyncScopeToProxy
from pentool.tui.screens.target import screen as target_module
from pentool.tui.screens.target.screen import TargetScreen
from pentool.tui.widgets.content_panel import ContentPanel


class _FakeNode:
    def __init__(
        self,
        path: str = "/",
        methods: set[str] | None = None,
        request_count: int = 1,
        *,
        in_scope: bool = False,
        source: str = "",
        host: str = "example.com",
        last_seen: datetime | None = None,
    ) -> None:
        self.path = path
        self.methods = set(methods) if methods is not None else {"GET"}
        self.request_count = request_count
        self.in_scope = in_scope
        self.source = source
        self.host = host
        self.last_seen = last_seen or datetime(2026, 1, 2, 3, 4, 5)


class _FakeSitemap:
    def __init__(self, api: "_FakeTargetApi") -> None:
        self._api = api
        self._scope_hosts: set[str] = set()
        self._scope_wildcards: set[str] = set()
        self.get_hosts_error: Exception | None = None
        self.get_tree_error: Exception | None = None

    def get_hosts(self) -> list[str]:
        if self.get_hosts_error is not None:
            raise self.get_hosts_error
        return list(self._api.tree.keys())

    def is_in_scope(self, host: str) -> bool:
        return host in self._scope_hosts

    def get_tree(self) -> dict:
        if self.get_tree_error is not None:
            raise self.get_tree_error
        return self._api.tree


class _FakeTargetApi:
    """Recording TargetAPI double for the Target screen."""

    def __init__(self, *, tree: dict | None = None, is_loaded: bool = True) -> None:
        self.tree: dict = tree if tree is not None else {}
        self.paths: dict[str, list[_FakeNode]] = {}
        self.is_loaded = is_loaded
        self.sitemap = _FakeSitemap(self)
        self.saved = 0
        self.loaded = 0
        self.closed = 0
        self.cleared = 0
        self.save_error: Exception | None = None
        self.load_error: Exception | None = None
        self.close_error: Exception | None = None
        self.clear_error: Exception | None = None
        self.set_scope_calls: list[tuple[str, bool]] = []
        self.set_scope_error: Exception | None = None
        self.added: list[tuple[object, bool]] = []
        self.add_error: Exception | None = None
        self.exported: list[str] = []
        self.export_error: Exception | None = None
        self.imported: list[dict] = []

    async def save(self) -> None:
        self.saved += 1
        if self.save_error is not None:
            raise self.save_error

    async def load(self) -> None:
        self.loaded += 1
        if self.load_error is not None:
            raise self.load_error

    async def close(self) -> None:
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error

    def get_hosts(self) -> list[str]:
        return list(self.tree.keys())

    def get_tree(self) -> dict:
        return self.tree

    def get_paths(self, host: str) -> list[_FakeNode]:
        return self.paths.get(host, [])

    def set_in_scope(self, host: str, value: bool) -> None:
        if self.set_scope_error is not None:
            raise self.set_scope_error
        self.set_scope_calls.append((host, value))
        if value:
            self.sitemap._scope_hosts.add(host)
        else:
            self.sitemap._scope_hosts.discard(host)

    def clear(self) -> None:
        if self.clear_error is not None:
            raise self.clear_error
        self.cleared += 1
        self.tree = {}
        self.paths = {}

    def add_request(self, req: object, count: bool = True) -> None:
        if self.add_error is not None:
            raise self.add_error
        self.added.append((req, count))

    def export_json(self, path: str) -> None:
        if self.export_error is not None:
            raise self.export_error
        self.exported.append(path)

    def export_project_data(self) -> dict:
        return {"sitemap": {"hosts": list(self.tree.keys())}}

    def import_project_data(self, data: dict) -> int:
        self.imported.append(data)
        return len(data.get("hosts", []))


class _FakeProxy:
    def __init__(self) -> None:
        self.set_scope_calls: list[list[str]] = []

    def set_scope(self, scope: list[str]) -> None:
        self.set_scope_calls.append(list(scope))


class _TargetHost(App[None]):
    def __init__(self, shared_api: _FakeTargetApi | None = None) -> None:
        super().__init__()
        self.shared_api = shared_api
        self.menus: list[tuple] = []
        self.pushed: list[tuple] = []
        self.posted: list[object] = []
        self.switched: list[str] = []
        self.crawl_started = 0
        self.crawl_finished = 0
        self.ensure_screen = AsyncMock(return_value=None)
        self.ensure_module_screen = AsyncMock(return_value=None)
        self._proxy: _FakeProxy | None = None
        self.db_path = ""
        self.shared_error: Exception | None = None
        self.post_error: Exception | None = None
        self.show_error: Exception | None = None

    def compose(self):
        yield TargetScreen(id="screen-target")

    def _sitemap_api_for_project(self):
        if self.shared_error is not None:
            raise self.shared_error
        return self.shared_api

    def show_context_menu(self, items, x, y, callback=None) -> None:
        if self.show_error is not None:
            raise self.show_error
        self.menus.append((items, x, y, callback))

    def push_screen(self, screen, callback=None, **kwargs) -> None:
        self.pushed.append((screen, callback))

    def post_message(self, message) -> bool:
        if self.post_error is not None:
            raise self.post_error
        self.posted.append(message)
        return super().post_message(message)

    def action_switch_module(self, module_id: str) -> None:
        self.switched.append(module_id)

    def spider_crawl_started(self) -> None:
        self.crawl_started += 1

    def spider_crawl_finished(self) -> None:
        self.crawl_finished += 1


@asynccontextmanager
async def _mounted(api: _FakeTargetApi | None):
    host = _TargetHost(shared_api=api)
    with override_event_bus(EventBus()):
        async with host.run_test() as pilot:
            await pilot.pause()
            screen = host.query_one(TargetScreen)
            yield host, screen, pilot


def _unwrap(name: str):
    return inspect.unwrap(getattr(TargetScreen, name))


def _tree_node(screen: TargetScreen) -> Tree:
    return screen.query_one("#site-tree", Tree)


def _host_node(screen: TargetScreen, host: str):
    tree = _tree_node(screen)
    for node in tree.root.children:
        if isinstance(node.data, dict) and node.data.get("host") == host and node.data.get("type") == "host":
            return node
    raise AssertionError(f"host node {host!r} not found")


def _all_labels(node) -> list[str]:
    return [str(child.label) for child in node.children]


def _panel_text(screen: TargetScreen) -> str:
    return screen.query_one("#detail-panel", ContentPanel).get_text()


def _select(screen: TargetScreen, node) -> None:
    screen.on_tree_node_selected(SimpleNamespace(node=node))


class TestMountAndTree:
    @pytest.mark.asyncio
    async def test_mount_builds_tree_with_scope_tech_and_nested_paths(self, monkeypatch: pytest.MonkeyPatch) -> None:
        nodes = [
            _FakeNode("/api/users/1", {"GET", "POST"}, 3, in_scope=True),
            _FakeNode("/api/users/2", {"GET"}, 1, in_scope=True),
            _FakeNode("/recon", {"PUT"}, 2, source="recon"),
            _FakeNode("/empty-methods", set(), 4),
        ]
        api = _FakeTargetApi(
            tree={"example.com": nodes, "other.example": [_FakeNode("/", {"GET"}, 1, host="other.example")]},
            is_loaded=True,
        )
        api.paths["example.com"] = nodes
        api.sitemap._scope_hosts = {"example.com"}
        tech = {"waf": {"detected": True, "name": "Cloudflare"}, "language": "PHP"}
        monkeypatch.setattr(
            "pentool.services.tech_detector.get_tech_cache",
            lambda host: tech if host == "example.com" else None,
        )

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            assert screen._api_shared is True
            assert screen._sitemap_loading is False
            tree = _tree_node(screen)
            assert str(tree.root.label) == "Site Map (2 hosts)"
            assert tree.root.is_expanded is True

            example = _host_node(screen, "example.com")
            example_label = str(example.label)
            assert "★ example.com" in example_label
            assert "(in scope)" in example_label
            assert "(10)" in example_label
            children = _all_labels(example)
            assert "WAF: Cloudflare | PHP" in children
            assert "api" in children
            assert "🛰 recon  [PUT] (2)" in children
            assert "empty-methods  [GET] (4)" in children
            recon_label = next(label for label in children if "[PUT] (2)" in label)
            assert recon_label.startswith("🛰")

            api_dir = next(c for c in example.children if c.data.get("type") == "dir" and c.data.get("dir") == "api")
            users_dir = next(c for c in api_dir.children if c.data.get("type") == "dir")
            assert str(users_dir.label) == "users"
            assert sorted(_all_labels(users_dir)) == ["1  [GET POST] (3)", "2  [GET] (1)"]

            other = _host_node(screen, "other.example")
            assert str(other.label) == "other.example (1)"
            assert _all_labels(other) == ["/  [GET] (1)"]
            # already_loaded branch: the live shared map is kept without DB round-trips
            assert api.saved == 0
            assert api.loaded == 0

    @pytest.mark.asyncio
    async def test_mount_with_unloaded_shared_api_flushes_and_loads(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"pre.example": [_FakeNode("/", {"GET"}, 2)]}, is_loaded=False)
        api.paths["pre.example"] = [_FakeNode("/", {"GET"}, 2)]
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            assert api.saved == 1
            assert api.loaded == 1
            assert str(_tree_node(screen).root.label) == "Site Map (1 hosts)"

    @pytest.mark.asyncio
    async def test_mount_with_empty_unloaded_api_loads_plainly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={}, is_loaded=False)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            assert api.saved == 0
            assert api.loaded == 1
            assert str(_tree_node(screen).root.label) == "Site Map (0 hosts)"


class TestSelectionDetails:
    @pytest.mark.asyncio
    async def test_selecting_host_and_path_nodes_fills_details(self, monkeypatch: pytest.MonkeyPatch) -> None:
        nodes = [
            _FakeNode("/api/x", {"GET", "POST"}, 3, in_scope=True),
            _FakeNode("/recon", {"PUT"}, 1, in_scope=True, source="recon"),
        ]
        api = _FakeTargetApi(tree={"example.com": nodes, "other.example": [_FakeNode("/", {"GET"}, 1)]})
        api.paths["example.com"] = nodes
        api.paths["other.example"] = [_FakeNode("/", {"GET"}, 1, host="other.example")]
        api.sitemap._scope_hosts = {"example.com"}
        monkeypatch.setattr(
            "pentool.services.tech_detector.get_tech_cache",
            lambda host: {"language": "PHP"} if host == "example.com" else None,
        )

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            example = _host_node(screen, "example.com")

            _select(screen, example)
            text = _panel_text(screen)
            assert "example.com" in text
            assert "In scope: YES" in text
            assert "Tech: PHP" in text
            assert "Endpoints: 2" in text
            assert "Total requests: 4" in text
            assert "Paths:" in text
            assert "/api/x  GET POST" in text
            assert screen._selected_host == "example.com"
            assert screen._selected_node_data is None

            other = _host_node(screen, "other.example")
            _select(screen, other)
            text = _panel_text(screen)
            assert "In scope: NO" in text
            assert "Endpoints: 1" in text
            assert "Tech:" not in text

            api_dir = next(c for c in example.children if c.data.get("type") == "dir")
            path_node = next(c for c in api_dir.children if c.data.get("type") == "path")
            _select(screen, path_node)
            text = _panel_text(screen)
            assert "example.com/api/x" in text
            assert "Methods: GET, POST" in text
            assert "Requests: 3" in text
            assert "Last seen: 2026-01-02 03:04" in text
            assert "In scope: YES" in text
            assert "Found by:" not in text
            assert screen._selected_node_data is path_node.data["node"]

            recon_node = next(
                c for c in example.children if c.data.get("type") == "path" and c.data["node"].source == "recon"
            )
            _select(screen, recon_node)
            assert "Found by:" in _panel_text(screen)
            assert "Recon" in _panel_text(screen)

    @pytest.mark.asyncio
    async def test_selection_guards_and_tech_cache_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        nodes = [_FakeNode("/a", {"GET"}, 2, in_scope=True)]
        api = _FakeTargetApi(tree={"example.com": nodes})
        api.paths["example.com"] = nodes
        api.sitemap._scope_hosts = {"example.com"}
        monkeypatch.setattr(
            "pentool.services.tech_detector.get_tech_cache",
            MagicMock(side_effect=RuntimeError("cache broken")),
        )
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            example = _host_node(screen, "example.com")

            # tech cache failure is logged but the rest of the details still render
            _select(screen, example)
            text = _panel_text(screen)
            assert "Endpoints: 1" in text
            assert "Tech:" not in text
            assert log.exception.called

            _select(screen, _tree_node(screen).root)  # data is None -> ignored
            assert _panel_text(screen) == text

            monkeypatch.setattr(target_module, "safe_query_one", lambda *a, **k: None)
            _select(screen, example)
            assert _panel_text(screen) == text


class TestContextMenuAndMessages:
    @pytest.mark.asyncio
    async def test_key_and_mouse_open_context_menu(self, monkeypatch: pytest.MonkeyPatch) -> None:
        nodes = [_FakeNode("/api/x", {"GET", "POST"}, 3, in_scope=True)]
        api = _FakeTargetApi(tree={"example.com": nodes})
        api.paths["example.com"] = nodes
        api.sitemap._scope_hosts = {"example.com"}
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            example = _host_node(screen, "example.com")
            _select(screen, example)
            tree = _tree_node(screen)

            screen.focused = None  # type: ignore[attr-defined]
            prevent = MagicMock()
            screen.on_key(SimpleNamespace(key="m", prevent_default=prevent))
            assert prevent.call_count == 1
            items, x, y, callback = host.menus[-1]
            assert [item[0] for item in items] == ["add_to_scanner", "add_scope", "remove_scope"]
            assert items[0][1] == "🔍 Send to Scanner: example.com"
            assert x == tree.region.x + 2
            assert y == tree.region.y + 3
            assert callback == screen._on_context_action

            # typing "m" inside a focused text widget must not open the menu
            screen.focused = SimpleNamespace(text="m")  # type: ignore[attr-defined]
            prevent = MagicMock()
            screen.on_key(SimpleNamespace(key="m", prevent_default=prevent))
            assert prevent.call_count == 1
            assert len(host.menus) == 1

            prevent = MagicMock()
            screen.on_key(SimpleNamespace(key="x", prevent_default=prevent))
            assert prevent.call_count == 0
            assert len(host.menus) == 1

            # selecting a path node adds "Send to Repeater" to the menu
            api_dir = next(c for c in example.children if c.data.get("type") == "dir")
            path_node = next(c for c in api_dir.children if c.data.get("type") == "path")
            _select(screen, path_node)
            screen.action_context_menu()
            items = host.menus[-1][0]
            assert [item[0] for item in items] == ["add_to_scanner", "send_repeater", "add_scope", "remove_scope"]
            assert items[1][1] == "↗️ Send to Repeater: /api/x"

            prevent = MagicMock()
            screen.on_mouse_down(
                SimpleNamespace(button=3, ctrl=False, screen_x=10, screen_y=20, prevent_default=prevent)
            )
            assert prevent.call_count == 1
            assert host.menus[-1][1:3] == (10, 20)

            prevent = MagicMock()
            screen.on_mouse_down(
                SimpleNamespace(button=1, ctrl=True, screen_x=11, screen_y=21, prevent_default=prevent)
            )
            assert prevent.call_count == 1
            assert host.menus[-1][1:3] == (11, 21)

            before = len(host.menus)
            prevent = MagicMock()
            screen.on_mouse_down(SimpleNamespace(button=1, ctrl=False, screen_x=1, screen_y=1, prevent_default=prevent))
            assert prevent.call_count == 0
            assert len(host.menus) == before

            screen._selected_host = None
            screen._show_context_menu_at(1, 2)
            assert len(host.menus) == before

            monkeypatch.setattr(screen, "query_one", MagicMock(side_effect=NoMatches("no tree")))
            screen._selected_host = "example.com"
            screen._show_context_menu_for_selected()
            assert host.menus[-1][1:3] == (5, 5)

    @pytest.mark.asyncio
    async def test_context_actions_post_messages(self, monkeypatch: pytest.MonkeyPatch) -> None:
        nodes = [_FakeNode("/api/x", {"GET", "POST"}, 3, in_scope=True)]
        api = _FakeTargetApi(tree={"example.com": nodes})
        api.sitemap._scope_hosts = {"example.com"}
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            scope_worker = MagicMock()
            screen._set_scope_worker = scope_worker  # type: ignore[method-assign]
            screen._selected_host = "example.com"

            screen._on_context_action("add_to_scanner")
            scanner_msgs = [m for m in host.posted if isinstance(m, SendHostToScanner)]
            assert [m.host for m in scanner_msgs] == ["example.com"]

            screen._on_context_action("send_repeater")
            assert not [m for m in host.posted if isinstance(m, SendToRepeater)]

            screen._selected_node_data = _FakeNode("/api/x", {"GET", "POST"}, 3, host="example.com")
            screen._on_context_action("send_repeater")
            repeater = [m for m in host.posted if isinstance(m, SendToRepeater)][-1]
            assert repeater.raw.startswith("GET /api/x HTTP/1.1\r\n")
            assert "Host: example.com" in repeater.raw
            assert notify.call_args.args[0] == "Sent GET /api/x to Repeater"

            screen._selected_node_data = _FakeNode("/empty", set(), 1, host="example.com")
            screen._on_context_action("send_repeater")
            assert notify.call_args.args[0] == "Sent GET /empty to Repeater"

            screen._on_context_action("add_scope")
            scope_worker.assert_called_with("example.com", True)
            screen._on_context_action("remove_scope")
            scope_worker.assert_called_with("example.com", False)

            screen._on_context_action("unknown_action")
            assert scope_worker.call_count == 2

            screen._selected_node_data = None
            screen._on_context_action("send_repeater")
            assert notify.call_count == 2

            screen._add_host_to_scanner(None)
            screen._add_host_to_scanner("second.example")
            scanner_msgs = [m for m in host.posted if isinstance(m, SendHostToScanner)]
            assert [m.host for m in scanner_msgs] == ["example.com", "second.example"]

            monkeypatch.setattr(host, "post_message", MagicMock(side_effect=RuntimeError("loop closed")))
            notify.reset_mock()
            screen._selected_node_data = _FakeNode("/api/x", {"GET"}, 1, host="example.com")
            screen._on_context_action("send_repeater")
            assert notify.call_count == 0

            screen._selected_host = None
            scope_worker.reset_mock()
            screen.action_add_to_scope()
            screen.action_remove_from_scope()
            scope_worker.assert_not_called()


class TestScopeActions:
    @pytest.mark.asyncio
    async def test_set_scope_worker_updates_map_proxy_and_tech(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/", {"GET"}, 1)]})
        api.sitemap._scope_hosts = {"old.example"}
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            auto = AsyncMock()
            screen._auto_detect_tech = auto  # type: ignore[method-assign]
            api.tree = {"example.com": [_FakeNode("/", {"GET"}, 1, in_scope=True)]}

            await _unwrap("_set_scope_worker")(screen, "example.com", True)
            await asyncio.sleep(0)

            assert ("example.com", True) in api.set_scope_calls
            assert api.saved == 1
            assert notify.call_args.args[0] == "Added example.com to scope"
            assert notify.call_args.kwargs.get("severity") == "information"
            sync = [m for m in host.posted if isinstance(m, SyncScopeToProxy)]
            assert [(m.host, m.in_scope) for m in sync] == [("example.com", True)]
            auto.assert_awaited_once_with("example.com")
            assert "★ example.com" in str(_host_node(screen, "example.com").label)

            host.posted.clear()
            notify.reset_mock()
            api.tree = {"*wild.example": [_FakeNode("/", {"GET"}, 1, in_scope=True)]}
            await _unwrap("_set_scope_worker")(screen, "*wild.example", True)
            await asyncio.sleep(0)
            assert notify.call_args.args[0] == "Added *wild.example to scope"
            assert not [m for m in host.posted if isinstance(m, SyncScopeToProxy)]
            assert auto.await_count == 1

            notify.reset_mock()
            await _unwrap("_set_scope_worker")(screen, "example.com", False)
            assert notify.call_args.args[0] == "Removed example.com from scope"

    @pytest.mark.asyncio
    async def test_set_scope_worker_error_is_logged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            api.save_error = RuntimeError("db locked")

            await _unwrap("_set_scope_worker")(screen, "example.com", True)

            assert log.exception.called
            assert not notify.called

    @pytest.mark.asyncio
    async def test_scope_rules_dialog_and_sync_worker(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"new.example": [_FakeNode("/", {"GET"}, 1)]})
        api.sitemap._scope_hosts = {"old.example"}
        api.sitemap._scope_wildcards = {".old.example", "*.legacy.example"}
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        from pentool.core import config as config_mod

        cfg = SimpleNamespace(ai_enabled=False, scope=[], save=MagicMock())
        monkeypatch.setattr(config_mod, "get_config", lambda: cfg)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            sync_worker = MagicMock()
            screen._sync_scope_rules = sync_worker  # type: ignore[method-assign]
            host._proxy = _FakeProxy()

            screen.action_open_scope_rules()
            dialog, callback = host.pushed[-1]
            assert type(dialog).__name__ == "ScopeDialog"
            assert screen._scope_config is None
            callback(None)
            assert screen._scope_config is None
            sync_worker.assert_not_called()

            full = ScopeConfig(hosts=["a.com", "b.com"], regex_include=["inc"], regex_exclude=["exc"])
            callback(full)
            assert screen._scope_config is full
            sync_worker.assert_called_once_with(["a.com", "b.com"])
            assert notify.call_args.args[0] == "Scope saved: 2 hosts, 1 include pattern, 1 exclude pattern"

            callback(ScopeConfig(hosts=["one.com"], regex_include=["p"]))
            assert notify.call_args.args[0] == "Scope saved: 1 host, 1 include pattern"

            callback(ScopeConfig())
            assert notify.call_args.args[0] == "Scope saved: no filters"

            # second dialog uses the saved config as the current value
            screen.action_open_scope_rules()
            assert host.pushed[-1][0]._cfg is screen._scope_config

            sync_worker = MagicMock()
            screen._sync_scope_rules = sync_worker  # type: ignore[method-assign]
            await _unwrap("_sync_scope_rules")(screen, ["new.example", "*.wild.example"])
            assert ("old.example", False) in api.set_scope_calls
            assert ("*.old.example", False) in api.set_scope_calls, "canonical wildcard suffix must get exactly one *"
            assert ("*.legacy.example", False) in api.set_scope_calls, "a star-prefixed entry must not become **"
            assert not [host_arg for host_arg, _value in api.set_scope_calls if host_arg.startswith("**")]
            assert ("*.wild.example", True) in api.set_scope_calls
            assert api.saved == 1
            assert host._proxy.set_scope_calls == [["new.example"]]
            assert cfg.scope == ["new.example"]
            cfg.save.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_sync_scope_rules_error_paths(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"a.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        from pentool.core import config as config_mod

        cfg = SimpleNamespace(ai_enabled=False, scope=[], save=MagicMock())
        monkeypatch.setattr(config_mod, "get_config", lambda: cfg)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            host._proxy = SimpleNamespace(set_scope=MagicMock(side_effect=RuntimeError("proxy closed")))

            await _unwrap("_sync_scope_rules")(screen, ["a.com"])

            assert any("proxy sync failed" in str(call) for call in log.exception.call_args_list)
            assert api.saved == 1
            assert cfg.save.call_count == 0

            api.set_scope_error = RuntimeError("sitemap locked")
            await _unwrap("_sync_scope_rules")(screen, ["b.com"])
            assert any("_sync_scope_rules failed" in str(call) for call in log.exception.call_args_list)


class TestClearExportProjectLifecycle:
    @pytest.mark.asyncio
    async def test_clear_worker_resets_map_and_details(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/", {"GET"}, 2)]})
        api.paths["example.com"] = [_FakeNode("/", {"GET"}, 2)]
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            _select(screen, _host_node(screen, "example.com"))
            assert _panel_text(screen) != ""

            await _unwrap("_clear_worker")(screen)

            assert api.cleared == 1
            assert str(_tree_node(screen).root.label) == "Site Map (0 hosts)"
            assert screen._selected_host is None
            assert screen._selected_node_data is None
            assert _panel_text(screen) == ""
            assert notify.call_args.args[0] == "Site map cleared"
            assert notify.call_args.kwargs.get("severity") == "information"

            worker = MagicMock()
            screen._clear_worker = worker  # type: ignore[method-assign]
            screen.action_clear()
            worker.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_clear_worker_error_paths(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        api.clear_error = RuntimeError("clear failed")
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]

            await _unwrap("_clear_worker")(screen)
            assert log.exception.called
            assert not notify.called

            api.clear_error = None
            real_query = screen.query_one

            def query(selector, *args, **kwargs):
                if selector == "#detail-panel":
                    raise NoMatches("detail missing")
                return real_query(selector, *args, **kwargs)

            screen.query_one = query  # type: ignore[method-assign]
            await _unwrap("_clear_worker")(screen)
            assert notify.call_args.args[0] == "Site map cleared"

    @pytest.mark.asyncio
    async def test_export_action_and_worker(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]
            worker = MagicMock()
            screen._export_worker = worker  # type: ignore[method-assign]

            screen.action_export_json()
            dialog, callback = host.pushed[-1]
            assert type(dialog).__name__ == "FileSelectorDialog"
            callback(None)
            worker.assert_not_called()
            target = str(tmp_path / "map.json")
            callback(target)
            worker.assert_called_once_with(target)

            await _unwrap("_export_worker")(screen, target)
            assert api.exported == [target]
            assert notify.call_args.args[0] == f"Exported: {target}"

            api.export_error = RuntimeError("disk full")
            await _unwrap("_export_worker")(screen, target)
            err.assert_called_once()
            assert err.call_args.args[1] == "Export failed"

    @pytest.mark.asyncio
    async def test_project_export_import_and_switch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        api.sitemap._scope_hosts = {"example.com"}
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            load = MagicMock()
            screen._load_sitemap = load  # type: ignore[method-assign]

            assert screen.project_export() == {"sitemap": {"hosts": ["example.com"]}}
            assert screen.project_import({"hosts": ["a", "b"]}) == 2
            assert api.imported == [{"hosts": ["a", "b"]}]
            load.assert_called_once_with()

            load.reset_mock()
            await screen.reload_from_project("db.sqlite")
            assert load.call_count == 1
            assert api.saved == 1
            assert api.closed == 0  # the shared API is owned by the app, the screen only flushes it
            assert screen._target_api is api
            assert screen._api_shared is True
            assert screen._load_serial >= 2

            load.reset_mock()
            await screen.reset_for_new_project()
            assert api.cleared == 1
            assert api.sitemap._scope_hosts == set()
            load.assert_called_once_with()

            screen._api_shared = False
            screen._target_api = api
            await screen.close_storage()
            assert api.saved == 3
            assert api.closed == 1

            api.clear_error = RuntimeError("cannot clear")
            await screen.reset_for_new_project()
            assert any("new project's site map not cleared" in str(c) for c in log.error.call_args_list)

    @pytest.mark.asyncio
    async def test_close_target_api_branches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            screen._target_api = None
            await screen._close_target_api()
            assert log.warning.call_count == 0

            screen._target_api = api
            screen._api_shared = True
            api.save_error = RuntimeError("save failed")
            await screen._close_target_api()
            assert screen._target_api is None
            assert screen._api_shared is False
            assert api.closed == 0
            assert any("not saved before switch" in str(c) for c in log.warning.call_args_list)

            api.save_error = None
            api.close_error = RuntimeError("close failed")
            screen._target_api = api
            screen._api_shared = False
            await screen._close_target_api()
            assert screen._target_api is None
            assert api.closed == 1
            assert any("connection not closed" in str(c) for c in log.warning.call_args_list)

    @pytest.mark.asyncio
    async def test_get_api_shared_fallback_and_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            screen._target_api = None
            screen._api_shared = False
            assert screen._get_api() is api
            assert screen._api_shared is True

            created = _FakeTargetApi(tree={})
            target_api_cls = MagicMock(return_value=created)
            monkeypatch.setattr("pentool.api.target_api.TargetAPI", target_api_cls)
            host.shared_api = None
            screen._target_api = None
            host.db_path = "proj.db"
            assert screen._get_api() is created
            assert screen._api_shared is False
            target_api_cls.assert_called_once_with(db_path="proj.db")

            host.shared_api = api
            host.shared_error = RuntimeError("app not ready")
            screen._target_api = None
            assert screen._get_api() is created
            assert log.debug.called


class TestShowUnmountAndLifecycleHooks:
    @pytest.mark.asyncio
    async def test_header_spec_and_ai_toggle(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={})
        from pentool.core import config as config_mod

        cfg = SimpleNamespace(ai_enabled=False)
        monkeypatch.setattr(config_mod, "get_config", lambda: cfg)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            spec = screen.header_spec()
            assert [a.action for a in spec.actions] == [
                "add_scope",
                "remove_scope",
                "scope_rules",
                "ai",
                "crawl_scope",
                "crawl_host",
                "export",
                "recon",
                "clear",
            ]
            ai_action = next(a for a in spec.actions if a.action == "ai")
            assert ai_action.enabled is False
            assert ai_action.label == "🤖 AI: OFF"

            screen._toggle_use_ai()
            assert screen._use_ai is False

            cfg.ai_enabled = True
            spec = screen.header_spec()
            assert next(a for a in spec.actions if a.action == "ai").enabled is True
            screen._toggle_use_ai()
            assert screen._use_ai is True
            assert next(a for a in screen.header_spec().actions if a.action == "ai").label == "🤖 AI: ON"
            screen._toggle_use_ai()
            assert screen._use_ai is False

    @pytest.mark.asyncio
    async def test_sync_ai_ui_clamps_and_logs_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={})
        from pentool.core import config as config_mod

        cfg = SimpleNamespace(ai_enabled=False)
        monkeypatch.setattr(config_mod, "get_config", lambda: cfg)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            screen._use_ai = True
            refresh = MagicMock()
            screen.refresh_header = refresh  # type: ignore[method-assign]

            screen._sync_ai_ui()
            assert screen._use_ai is False
            refresh.assert_called_once_with()

            log = MagicMock()
            monkeypatch.setattr(target_module, "logger", log)
            monkeypatch.setattr(config_mod, "get_config", MagicMock(side_effect=RuntimeError("config broken")))
            screen._sync_ai_ui()
            assert log.warning.called

    @pytest.mark.asyncio
    async def test_on_show_refreshes_or_loads(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            after = MagicMock()
            screen.call_after_refresh = after  # type: ignore[method-assign]
            sync = MagicMock()
            screen._sync_ai_ui = sync  # type: ignore[method-assign]

            screen.on_show()
            sync.assert_called_once_with()
            after.assert_called_once_with(screen._refresh_tree)

            screen._sitemap_ready.clear()
            screen._sitemap_loading = True
            load = MagicMock()
            screen._load_sitemap = load  # type: ignore[method-assign]
            screen.on_show()
            load.assert_not_called()

            screen._sitemap_loading = False
            screen.on_show()
            load.assert_called_once_with()

            log = MagicMock()
            monkeypatch.setattr(target_module, "logger", log)

            class _BrokenEvent:
                def is_set(self) -> bool:
                    raise RuntimeError("event broken")

            screen._sitemap_ready = _BrokenEvent()  # type: ignore[assignment]
            screen.on_show()
            assert log.debug.called

    @pytest.mark.asyncio
    async def test_on_unmount_flushes_and_cancels_crawl(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            saved_coro = SimpleNamespace(close=MagicMock())
            screen._do_save_sitemap = MagicMock(return_value=saved_coro)  # type: ignore[method-assign]
            run_worker = MagicMock()
            screen.run_worker = run_worker  # type: ignore[method-assign]
            workers = MagicMock()
            workers.cancel_group.return_value = 1
            monkeypatch.setattr(TargetScreen, "workers", property(lambda self: workers))
            screen._sitemap_dirty = True

            screen.on_unmount()

            assert screen._sitemap_dirty is False
            run_worker.assert_called_once_with(saved_coro, group=screen.SAVE_WORKER_GROUP, exit_on_error=False)
            workers.cancel_group.assert_called_once_with(screen, TargetScreen.CRAWL_GROUP)
            assert host.crawl_finished == 1

            # run_worker rejected the coroutine -> it is closed, logged, crawl still cancelled
            log.reset_mock()
            saved_coro = SimpleNamespace(close=MagicMock())
            screen._do_save_sitemap = MagicMock(return_value=saved_coro)  # type: ignore[method-assign]
            screen.run_worker = MagicMock(side_effect=RuntimeError("node gone"))  # type: ignore[method-assign]
            screen._sitemap_dirty = True
            screen.on_unmount()
            saved_coro.close.assert_called_once_with()
            assert any("not flushed on unmount" in str(c) for c in log.error.call_args_list)

            # cancel_group failure stops early (and is logged)
            log.reset_mock()
            workers.cancel_group.side_effect = RuntimeError("workers gone")
            screen.on_unmount()
            assert any("cancel_group failed" in str(c) for c in log.exception.call_args_list)

            # spider_crawl_finished failure is logged too
            log.reset_mock()
            workers.cancel_group.side_effect = None
            workers.cancel_group.return_value = 1
            monkeypatch.setattr(host, "spider_crawl_finished", MagicMock(side_effect=RuntimeError("boom")))
            screen.on_unmount()
            assert any("spider_crawl_finished failed" in str(c) for c in log.exception.call_args_list)


class TestTechNodeFlushAndLoadBranches:
    @pytest.mark.asyncio
    async def test_update_tech_node_replaces_and_removes_leaf(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/", {"GET"}, 1)]})
        api.sitemap._scope_hosts = {"example.com"}
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            example = _host_node(screen, "example.com")
            assert not any(c.data.get("type") == "tech" for c in example.children)

            screen._update_tech_node("example.com", {"language": "PHP"})
            tech_children = [c for c in example.children if isinstance(c.data, dict) and c.data.get("type") == "tech"]
            assert [str(c.label) for c in tech_children] == ["PHP"]

            log.reset_mock()
            screen._update_tech_node("example.com", {"language": "Ruby"})
            tech_children = [c for c in example.children if isinstance(c.data, dict) and c.data.get("type") == "tech"]
            assert [str(c.label) for c in tech_children] == ["Ruby"], "the new tech leaf must replace the old one"
            assert not log.debug.called, "replacing the tech leaf must not hit the exception path"

            screen._update_tech_node("example.com", {})
            tech_children = [c for c in example.children if isinstance(c.data, dict) and c.data.get("type") == "tech"]
            assert tech_children == [], "an empty profile must remove the stale tech leaf"

            screen._update_tech_node("missing.example", {"language": "PHP"})
            assert str(example.label).startswith("★ example.com")

        unmounted = TargetScreen()
        unmounted._update_tech_node("example.com", {"language": "PHP"})

    @pytest.mark.asyncio
    async def test_refresh_tree_and_mark_dirty_error_paths(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            api.tree["second.example"] = [_FakeNode("/", host="second.example")]
            screen._refresh_tree()
            assert str(_tree_node(screen).root.label) == "Site Map (2 hosts)"

            api.sitemap.get_tree_error = RuntimeError("tree broken")
            screen._refresh_tree()
            assert any("_refresh_tree" in str(c) for c in log.warning.call_args_list)
            api.sitemap.get_tree_error = None

            screen.set_timer = MagicMock(side_effect=RuntimeError("no timers"))  # type: ignore[method-assign]
            screen._mark_sitemap_dirty()
            assert screen._sitemap_dirty is True
            assert log.debug.called

            screen.set_timer = MagicMock(return_value="timer")  # type: ignore[method-assign]
            screen._mark_sitemap_dirty(delay=0.1)
            screen.set_timer.assert_called_once()
            assert screen._sitemap_dirty is True
            screen._sitemap_dirty = False

            screen._sitemap_dirty = False
            start_worker = MagicMock()
            screen._start_save_worker = start_worker  # type: ignore[method-assign]
            screen._flush_sitemap_sync()
            start_worker.assert_not_called()

            screen._sitemap_dirty = True
            failed_coro = None

            def failing_start(coro, name: str) -> None:
                nonlocal failed_coro
                failed_coro = coro
                raise RuntimeError("no worker")

            screen._start_save_worker = failing_start  # type: ignore[method-assign]
            log.reset_mock()
            screen._flush_sitemap_sync()
            assert screen._sitemap_dirty is True
            assert failed_coro is not None
            assert inspect.getcoroutinestate(failed_coro) == "CORO_CLOSED", (
                "the unscheduled save coroutine must be closed on the error path"
            )
            assert any("flush not started" in str(c) for c in log.error.call_args_list)

            real_save = screen._do_save_sitemap
            started: list[object] = []

            def fake_start(coro, name: str) -> None:
                started.append((coro, name))
                coro.close()

            screen._start_save_worker = fake_start  # type: ignore[method-assign]
            screen._sitemap_dirty = True
            screen._flush_sitemap_sync()
            assert screen._sitemap_dirty is False
            assert started and started[0][1].startswith("target-save-")
            assert callable(real_save)

            api.save_error = RuntimeError("disk full")
            log.reset_mock()
            await screen._do_save_sitemap()
            assert any("site map not saved" in str(c) for c in log.error.call_args_list)
            api.save_error = None

            screen._sitemap_dirty = True
            await screen.flush_sitemap()
            assert api.saved == 2
            assert screen._sitemap_dirty is False

            await screen.flush_sitemap()
            assert api.saved == 2

        unmounted = TargetScreen()
        unmounted._sitemap_dirty = True
        unmounted._start_save_worker = MagicMock()  # type: ignore[method-assign]
        unmounted._flush_sitemap_sync()
        assert unmounted._sitemap_dirty is True
        unmounted._start_save_worker.assert_not_called()

    @pytest.mark.asyncio
    async def test_add_request_from_proxy_variants_and_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        from pentool.utils.parser import ParsedRequest

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            screen.call_after_refresh = MagicMock()  # type: ignore[method-assign]
            screen.set_timer = MagicMock()  # type: ignore[method-assign]

            parsed = ParsedRequest(method="GET", url="https://example.com/a", headers={"Host": "example.com"})
            screen.add_request_from_proxy(parsed)
            assert api.added[-1][0] is parsed
            assert api.added[-1][1] is True

            intercepted = SimpleNamespace(
                method="POST", url="https://example.com/b", headers={"Host": "example.com"}, body="x"
            )
            screen.add_request_from_proxy(intercepted)
            added_req = api.added[-1][0]
            assert added_req.method == "POST"
            assert added_req.url == "https://example.com/b"
            assert added_req.body == "x"
            assert screen._sitemap_dirty is True

            api.add_error = RuntimeError("map broken")
            log.reset_mock()
            screen.add_request_from_proxy(parsed)
            assert log.warning.called
            screen._sitemap_dirty = False

    @pytest.mark.asyncio
    async def test_wait_ready_timeout_and_load_branches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        unmounted = TargetScreen()
        assert await unmounted.wait_sitemap_ready(timeout=0.01) is False
        assert log.warning.called

        nodes = [_FakeNode("/a", {"GET"}, 1)]
        api = _FakeTargetApi(tree={"example.com": nodes})
        api.paths["example.com"] = nodes
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True

            # scope restore + error isolation in _load_worker
            api.set_scope_calls.clear()
            log.reset_mock()
            await _unwrap("_load_worker")(screen, {"keep.example"}, screen._load_serial)
            assert ("keep.example", True) in api.set_scope_calls

            api.set_scope_error = RuntimeError("cannot set scope")
            await _unwrap("_load_worker")(screen, {"bad.example"}, screen._load_serial)
            assert any("scope not restored" in str(c) for c in log.exception.call_args_list)
            api.set_scope_error = None

            # a superseded serial must not rebuild the tree nor mark the map ready
            screen._sitemap_ready.clear()
            screen._sitemap_loading = True
            api.tree["stale.example"] = [_FakeNode("/", host="stale.example")]
            screen._load_serial = 99
            await _unwrap("_load_worker")(screen, set(), 5)
            assert screen._sitemap_ready.is_set() is False
            assert screen._sitemap_loading is True
            assert "stale.example" not in _all_labels(_tree_node(screen).root)

            # load failure is logged, and the ready event is still set in finally
            screen._load_serial = 100
            screen._sitemap_ready.clear()
            api.is_loaded = False
            api.load_error = RuntimeError("db read failed")
            log.reset_mock()
            await _unwrap("_load_worker")(screen, set(), 100)
            assert any("_load_worker failed" in str(c) for c in log.exception.call_args_list)
            assert screen._sitemap_ready.is_set() is True
            assert screen._sitemap_loading is False
            api.load_error = None
            api.is_loaded = True

    @pytest.mark.asyncio
    async def test_load_sitemap_error_branches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (_host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            worker = MagicMock()
            screen._load_worker = worker  # type: ignore[method-assign]
            screen._target_api = api
            api.sitemap._scope_hosts = {"example.com"}
            screen._selected_host = "example.com"
            screen._selected_node_data = object()

            # normal pass: scope hosts collected and passed to the load worker
            screen._load_sitemap()
            worker.assert_called_once()
            assert worker.call_args.args[0] == {"example.com"}
            assert screen._selected_host is None
            assert screen._selected_node_data is None
            assert screen._sitemap_loading is True

            worker.reset_mock()
            api.sitemap.get_hosts_error = RuntimeError("sitemap broken")
            real_query = screen.query_one

            def query(selector, *args, **kwargs):
                if selector == "#detail-panel":
                    raise NoMatches("detail missing")
                return real_query(selector, *args, **kwargs)

            screen.query_one = query  # type: ignore[method-assign]

            screen._load_sitemap()

            assert any("scope hosts not collected" in str(c) for c in log.exception.call_args_list)
            worker.assert_called_once()
            assert worker.call_args.args[0] == set()
            assert screen._sitemap_loading is True


class TestReconPrefill:
    @pytest.mark.asyncio
    async def test_header_open_recon_prefills_domain_from_cursor_node(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import sys
        import types

        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        fake_recon_module = types.ModuleType("pentool.tui.screens.recon.screen")
        fake_recon_module.ReconScreen = object
        monkeypatch.setitem(sys.modules, "pentool.tui.screens.recon.screen", fake_recon_module)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            domain_input = SimpleNamespace(value="")
            fake_recon = SimpleNamespace(query_one=MagicMock(return_value=domain_input))
            host.ensure_module_screen = AsyncMock(return_value=fake_recon)
            captured: list[object] = []
            screen.run_worker = lambda coro, **kwargs: captured.append(coro)  # type: ignore[method-assign]
            real_query = screen.query_one

            def query(selector, *args, **kwargs):
                if selector == "#site-tree":
                    return SimpleNamespace(cursor_node=SimpleNamespace(label="https://Example.COM:8443/app"))
                return real_query(selector, *args, **kwargs)

            screen.query_one = query  # type: ignore[method-assign]

            screen._header_open_recon()
            assert host.switched == ["recon"]
            assert len(captured) == 1
            await captured[0]

            assert domain_input.value == "example.com"
            host.ensure_module_screen.assert_awaited_once()
            assert host.ensure_module_screen.await_args.args[0] == "recon"

    @pytest.mark.asyncio
    async def test_header_open_recon_falls_back_to_selected_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetApi(tree={"example.com": [_FakeNode("/")]})
        log = MagicMock()
        monkeypatch.setattr(target_module, "logger", log)
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            captured: list[object] = []
            screen.run_worker = lambda coro, **kwargs: captured.append(coro)  # type: ignore[method-assign]

            # cursor node label without a scheme but with a dot -> host part before the port
            captured.clear()
            screen.query_one = MagicMock(
                return_value=SimpleNamespace(cursor_node=SimpleNamespace(label="Example.NET:8080"))
            )
            screen._header_open_recon()
            assert len(captured) == 1
            captured[0].close()

            # cursor node label has no dot/scheme -> domain empty -> fallback to selection
            captured.clear()
            screen.query_one = MagicMock(return_value=SimpleNamespace(cursor_node=SimpleNamespace(label="plain")))
            screen._selected_host = "selected.example"
            screen._header_open_recon()
            assert host.switched[-1] == "recon"
            assert len(captured) == 1
            captured[0].close()

            # query_one raising NoMatches also falls back (and is logged)
            captured.clear()
            screen.query_one = MagicMock(side_effect=NoMatches("no tree"))
            screen._header_open_recon()
            assert len(captured) == 1
            captured[0].close()
            assert log.debug.called

            # no domain and no selection -> no prefill worker, but Recon still opens
            captured.clear()
            screen._selected_host = None
            screen.query_one = MagicMock(return_value=SimpleNamespace(cursor_node=None))
            screen._header_open_recon()
            assert captured == []
            assert len(host.switched) == 4
            assert set(host.switched) == {"recon"}

    @pytest.mark.asyncio
    async def test_prefill_recon_domain_normalises_and_handles_missing_screen(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sys
        import types

        api = _FakeTargetApi(tree={})
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", lambda host: None)
        fake_recon_module = types.ModuleType("pentool.tui.screens.recon.screen")
        fake_recon_module.ReconScreen = object
        monkeypatch.setitem(sys.modules, "pentool.tui.screens.recon.screen", fake_recon_module)

        async with _mounted(api) as (host, screen, _pilot):
            assert await screen.wait_sitemap_ready(timeout=2.0) is True
            domain_input = SimpleNamespace(value="")
            host.ensure_module_screen = AsyncMock(
                return_value=SimpleNamespace(query_one=MagicMock(return_value=domain_input))
            )

            await screen._prefill_recon_domain("https://Example.COM:8443/path?q=1")
            assert domain_input.value == "example.com"

            await screen._prefill_recon_domain("sub.example.org:8080/xxx")
            assert domain_input.value == "sub.example.org"

            await screen._prefill_recon_domain("  plain.example  ")
            assert domain_input.value == "plain.example"

            host.ensure_module_screen = AsyncMock(return_value=None)
            domain_input.value = "unchanged"
            await screen._prefill_recon_domain("other.example")
            assert domain_input.value == "unchanged"

            host.ensure_module_screen = AsyncMock(side_effect=RuntimeError("recon unavailable"))
            log = MagicMock()
            monkeypatch.setattr(target_module, "logger", log)
            await screen._prefill_recon_domain("other.example")
            assert log.debug.called
