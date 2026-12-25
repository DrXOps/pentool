"""Unit tests for the Proxy history-actions module (ARCH-PROXY-2).

Drives `history_actions` through fake host objects (no Textual app): row actions
(send/copy/save/delete), context menu wiring, scope toggle for a selected row,
mark/comment edits, raw request fallback and the thin ProxyScreen delegates.
"""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest
from textual.css.query import NoMatches

from pentool.tui.messages import SendHostToScanner, SendToIntruder, SendToRepeater, SendToTarget, SyncScopeToTarget
from pentool.tui.screens.proxy import history_actions as actions
from pentool.tui.screens.proxy.screen import ProxyScreen, _raw_request_from_entry
from pentool.utils.parser import ParsedRequest


async def _noop() -> None:
    return None


class _Service:
    def __init__(self, ready: bool = True) -> None:
        self.ready = ready
        self.entries: dict[int, dict] = {}
        self.deleted: list[int] = []
        self.colors: list[tuple] = []
        self.tags: list[tuple] = []
        self.comments: list[tuple] = []
        self.delete_error: Exception | None = None

    def is_storage_ready(self) -> bool:
        return self.ready

    async def get_full_entry(self, row_id: int):  # noqa: ANN202
        return self.entries.get(row_id)

    async def delete_request(self, row_id: int) -> None:
        if self.delete_error is not None:
            raise self.delete_error
        self.deleted.append(row_id)

    async def update_color(self, request_id: int, color: str) -> None:
        self.colors.append((request_id, color))

    async def update_tags(self, request_id: int, tag: str) -> None:
        self.tags.append((request_id, tag))

    async def update_comment(self, request_id: int, comment: str) -> None:
        self.comments.append((request_id, comment))


class _App:
    def __init__(self) -> None:
        self.posted: list = []
        self.pushed: list[tuple] = []
        self.switched: list[str] = []
        self.menus: list[tuple] = []

    def post_message(self, msg) -> None:  # noqa: ANN001
        self.posted.append(msg)

    def push_screen(self, screen, callback=None) -> None:  # noqa: ANN001
        self.pushed.append((screen, callback))

    def action_switch_module(self, module_id: str) -> None:
        self.switched.append(module_id)

    def show_context_menu(self, items, x, y, callback=None) -> None:  # noqa: ANN001
        self.menus.append((items, x, y, callback))


class _Host:
    def __init__(self) -> None:
        self._selected_req_id = None
        self._selected_ws_req_id = None
        self._rendered_entry = None
        self._current_comment = ""
        self._proxy_service = None
        self._http = SimpleNamespace(rows=[], filters=None)
        self.proxy = SimpleNamespace(scope=[], is_in_scope=lambda _h: False)
        self.app = _App()
        self.widgets: dict = {}
        self.events: list[tuple] = []
        self.workers: list[tuple] = []
        self.notices: list[tuple] = []
        self.notified: list[tuple] = []
        self._selected_host = ""
        self.selected_parsed = None
        self.toggle_inspector_calls = 0
        self.check_marks: dict = {}
        self.paint_marks: dict = {}

    # ── widget/DOM surface ───────────────────────────────────────────────────

    def query_one(self, selector: str, expect: type | None = None):  # noqa: ANN202
        if selector in self.widgets:
            return self.widgets[selector]
        raise NoMatches(f"No nodes match {selector!r}")

    def run_worker(self, coro, **kwargs) -> None:  # noqa: ANN001, ANN003
        self.workers.append((coro.cr_code.co_name, kwargs))
        if inspect.iscoroutine(coro):
            coro.close()

    def notify(self, message: str, **kwargs) -> None:  # noqa: ANN003
        self.notified.append((message, kwargs))

    def notify_user(self, message: str, **kwargs) -> None:  # noqa: ANN003
        self.notices.append((message, kwargs))

    def cm_open_text_menu(self, x: int, y: int) -> None:
        self.events.append(("cm_text", x, y))

    def _get_proxy(self):  # noqa: ANN202
        return self.proxy

    def _get_selected_host_sync(self) -> str:
        return self._selected_host

    def _open_context_menu(self, x: int, y: int) -> None:
        self.events.append(("open_context_menu", x, y))

    def _on_ctx_action(self, action: str) -> None:
        self.events.append(("ctx_action", action))

    def _is_in_text_panel(self, widget) -> bool:  # noqa: ANN001
        return bool(widget and getattr(widget, "id", None) in actions.TEXT_PANEL_IDS)

    # ── action seams (record args; return coroutine for run_worker) ──────────

    def _do_send_to(self, target: str):
        self.events.append(("do_send_to", target))
        return _noop()

    def _send_to_intruder(self) -> None:
        self.events.append(("send_to_intruder",))

    def action_send_to_repeater(self) -> None:
        self.events.append(("action_send_to_repeater",))

    def action_toggle_inspector(self) -> None:
        self.toggle_inspector_calls += 1

    def _auto_add_host_to_target(self, url: str) -> None:
        self.events.append(("auto_add_host", url))

    def _do_lightpanda(self):
        self.events.append(("do_lightpanda",))
        return _noop()

    def _do_copy_url(self):
        self.events.append(("do_copy_url",))
        return _noop()

    def _do_copy_as(self, action: str):
        self.events.append(("do_copy_as", action))
        return _noop()

    def _do_open_in_browser(self):
        self.events.append(("do_open_in_browser",))
        return _noop()

    def _do_save_request_txt(self):
        self.events.append(("do_save_request_txt",))
        return _noop()

    def _do_delete_selected(self):
        self.events.append(("do_delete_selected",))
        return _noop()

    def _do_scope_action(self, add: bool):
        self.events.append(("do_scope_action", add))
        return _noop()

    def _sync_target_host_scope(self, host: str, in_scope: bool) -> None:
        self.events.append(("sync_target_scope", host, in_scope))

    async def _save_scope_setting(self, hosts: list[str]) -> None:
        self.events.append(("save_scope_setting", tuple(hosts)))

    async def _reload_table(self, filters=None) -> None:  # noqa: ANN001
        self.events.append(("reload_table", filters))

    async def _get_selected_parsed(self):  # noqa: ANN202
        return self.selected_parsed

    def _mark_dialog(self) -> None:
        self.events.append(("mark_dialog",))

    def _comment_dialog(self) -> None:
        self.events.append(("comment_dialog",))

    def _scope_action_for_selected(self, add: bool) -> None:
        self.events.append(("scope_action_for_selected", add))

    def _copy_as(self, action: str) -> None:
        self.events.append(("copy_as", action))

    def _save_request_txt(self) -> None:
        self.events.append(("save_request_txt",))

    def _delete_selected_request(self) -> None:
        self.events.append(("delete_selected_request",))

    def _mark_request(self, request_id: int, color: str):
        self.paint_marks[(request_id, color)] = True
        return _noop()

    def _save_comment(self, request_id: int, comment: str):
        self.paint_marks[(request_id, comment)] = True
        return _noop()

    def _select_row(self, row_idx: int) -> None:
        self.paint_marks["select_row"] = row_idx

    def _show_context_menu_at_cursor(self) -> None:
        self.events.append(("show_context_menu_at_cursor",))

    def _copy_selected_url(self) -> None:
        self.events.append(("copy_selected_url",))

    def _open_in_lightpanda(self) -> None:
        self.events.append(("open_in_lightpanda",))


class _Event:
    def __init__(self, **kwargs: object) -> None:
        self.stop_calls = 0
        self.__dict__.update(kwargs)

    def stop(self) -> None:
        self.stop_calls += 1


def _entry(row_id: int = 7, url: str = "https://api.example.com/v1/items?debug=1") -> dict:
    return {
        "id": row_id,
        "method": "POST",
        "url": url,
        "request_headers": {"Content-Type": "application/json", "X-Test": "1"},
        "request_body": '{"a": 1}',
    }


# ── raw request helper ───────────────────────────────────────────────────────


def test_raw_request_from_entry_builds_request_and_dedupes_host() -> None:
    raw = actions.raw_request_from_entry(_entry())
    assert raw.startswith("POST /v1/items?debug=1 HTTP/1.1\r\n")
    assert "Host: api.example.com" in raw
    assert raw.endswith('{"a": 1}')

    raw2 = actions.raw_request_from_entry(
        _entry(url="http://x.test/", row_id=1) | {"request_headers": {"host": "kept"}}
    )
    assert raw2.count("host:") + raw2.count("Host:") == 1

    raw3 = actions.raw_request_from_entry({"method": None, "url": None, "request_headers": "not-a-dict"})
    assert raw3.startswith("GET / HTTP/1.1\r\n\r\n")

    assert _raw_request_from_entry(_entry()) == raw, "screen keeps the _raw_request_from_entry wrapper"


# ── row actions ──────────────────────────────────────────────────────────────


def test_show_context_menu_at_cursor_uses_table_geometry_or_fallback(monkeypatch) -> None:
    host = _Host()
    table = SimpleNamespace(region=SimpleNamespace(x=3, y=4), cursor_row=2)
    host.widgets["#request-list"] = table
    actions.show_context_menu_at_cursor(host)
    assert host.events[-1] == ("open_context_menu", 5, 7)

    host2 = _Host()
    debug: list[tuple] = []
    monkeypatch.setattr(actions.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))
    actions.show_context_menu_at_cursor(host2)
    assert host2.events[-1] == ("open_context_menu", 10, 5)
    assert debug and "context menu position unknown" in str(debug[0][0])


def test_row_action_wrappers_guard_selection_and_record(monkeypatch) -> None:
    host = _Host()
    actions.action_send_to_repeater(host)
    actions.send_to_intruder(host)
    actions.copy_selected_url(host)
    actions.open_in_lightpanda(host)
    assert host.workers == [] and host.events == []

    host._selected_req_id = 7
    actions.action_send_to_repeater(host)
    actions.send_to_intruder(host)
    actions.copy_selected_url(host)
    actions.open_in_lightpanda(host)
    actions.copy_as(host, "copy_curl")
    actions.open_in_browser(host)
    actions.save_request_txt(host)
    actions.delete_selected_request(host)
    actions.scope_action_for_selected(host, True)
    assert len(host.workers) == 9
    assert [name for name, _kw in host.workers].count("_noop") == 9
    assert ("do_send_to", "repeater") in host.events
    assert ("do_send_to", "intruder") in host.events
    assert ("do_copy_as", "copy_curl") in host.events
    assert ("do_scope_action", True) in host.events

    actions.action_copy_url(host)
    assert ("copy_selected_url",) in host.events
    actions.action_context_menu(host)
    assert ("show_context_menu_at_cursor",) in host.events
    actions.action_hide_detail(host)
    assert host.toggle_inspector_calls == 1

    host.app.posted.clear()
    host._selected_host = ""
    actions.action_send_to_scanner(host)
    assert host.app.posted == []
    host._selected_host = "example.com"
    actions.action_send_to_scanner(host)
    assert len(host.app.posted) == 1 and isinstance(host.app.posted[0], SendHostToScanner)
    assert host.app.posted[0].host == "example.com"


def test_action_open_in_browser_and_scanner_crash_handling(monkeypatch) -> None:
    host = _Host()
    host._open_in_lightpanda = lambda: (_ for _ in ()).throw(RuntimeError("viewer broke"))  # type: ignore[method-assign]
    errors: list[tuple] = []
    infos: list[tuple] = []
    monkeypatch.setattr(actions.logger, "error", lambda msg, *a, **k: errors.append((msg, a)))
    monkeypatch.setattr(actions.logger, "info", lambda msg, *a: infos.append((msg, a)))

    actions.action_open_in_browser(host)

    assert infos and infos[0][1][0] is None
    assert errors and errors[0][0] == "action_open_in_browser crashed: %s"


@pytest.mark.asyncio
async def test_do_send_to_builds_raw_and_posts_to_target() -> None:
    host = _Host()
    assert await actions.do_send_to(host, "repeater") is None

    service = _Service()
    service.entries[7] = _entry()
    host._proxy_service = service
    host._selected_req_id = 7
    await actions.do_send_to(host, "repeater")
    assert any(
        msg.raw.startswith("POST /v1/items?debug=1 HTTP/1.1")
        for msg in host.app.posted
        if isinstance(msg, SendToRepeater)
    )
    assert ("auto_add_host", "https://api.example.com/v1/items?debug=1") in host.events

    host.app.posted.clear()
    await actions.do_send_to(host, "intruder")
    assert len(host.app.posted) == 1 and isinstance(host.app.posted[0], SendToIntruder)
    assert host.app.posted[0].raw.startswith("POST /v1/items?debug=1 HTTP/1.1")

    host.app.posted.clear()
    await actions.do_send_to(host, "other")
    assert host.app.posted == []

    host._proxy_service = _Service(ready=False)
    await actions.do_send_to(host, "repeater")
    assert host.app.posted == []


def test_auto_add_host_to_target_posts_and_logs_errors(monkeypatch) -> None:
    host = _Host()
    actions.auto_add_host_to_target(host, "https://example.com/a")
    assert len(host.app.posted) == 1 and isinstance(host.app.posted[0], SendToTarget)
    assert isinstance(host.app.posted[0].req, ParsedRequest)
    assert host.app.posted[0].req.url == "https://example.com/a"

    debug: list[tuple] = []
    monkeypatch.setattr(actions.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))

    class _BadApp:
        def post_message(self, msg) -> None:  # noqa: ANN001
            raise RuntimeError("no app")

    host.app = _BadApp()
    actions.auto_add_host_to_target(host, "https://example.com/a")
    assert debug and "host not auto-added" in str(debug[0][0])


@pytest.mark.asyncio
async def test_lightpanda_copy_url_and_browser_actions(monkeypatch) -> None:
    host = _Host()
    viewer_calls: list[str] = []
    monkeypatch.setattr(
        "pentool.tui.dialogs.lightpanda_viewer.LightpandaViewer",
        lambda url: viewer_calls.append(url) or SimpleNamespace(url=url),
    )
    await actions.do_lightpanda(host)
    assert viewer_calls == []

    host.selected_parsed = ParsedRequest(method="GET", url="https://example.com/", headers={}, body="")
    await actions.do_lightpanda(host)
    assert viewer_calls == ["https://example.com/"]
    assert len(host.app.pushed) == 1

    copied: list[str] = []
    monkeypatch.setattr("pentool.utils.copy_as.copy_to_clipboard", lambda text: copied.append(text) or True)
    await actions.do_copy_url(host)
    assert copied == ["https://example.com/"]
    assert host.notices[-1] == ("URL copied", {"timeout": 2})

    monkeypatch.setattr("pentool.utils.copy_as.copy_to_clipboard", lambda text: False)
    await actions.do_copy_url(host)
    assert host.notices[-1][0] == "Could not copy to clipboard"
    assert host.notices[-1][1]["severity"] == "warning"

    opened: list[str] = []
    monkeypatch.setattr("pentool.utils.copy_as.open_in_browser", lambda url: opened.append(url))
    await actions.do_open_in_browser(host)
    assert opened == ["https://example.com/"]
    assert host.notices[-1] == ("Opening: https://example.com/", {"timeout": 2})

    host.selected_parsed = None
    await actions.do_copy_url(host)
    await actions.do_open_in_browser(host)
    assert len(copied) == 1 and opened == ["https://example.com/"]


@pytest.mark.asyncio
async def test_copy_as_variants_and_clipboard_feedback(monkeypatch) -> None:
    host = _Host()
    host.selected_parsed = ParsedRequest(method="GET", url="https://example.com/", headers={}, body="")
    copied: list[str] = []
    monkeypatch.setattr("pentool.utils.copy_as.copy_to_clipboard", lambda text: copied.append(text) or True)
    for action, attr in {
        "copy_curl": "copy_as_curl",
        "copy_fetch": "copy_as_fetch",
        "copy_ffuf": "copy_as_ffuf",
        "copy_sqlmap": "copy_as_sqlmap",
        "copy_nmap": "copy_as_nmap",
        "copy_jwt": "copy_as_jwt_tool",
    }.items():
        monkeypatch.setattr(
            f"pentool.utils.copy_as.{attr}",
            lambda parsed, _action=action: f"TEXT-{_action}",
        )
    await actions.do_copy_as(host, "unknown")
    assert copied == []

    await actions.do_copy_as(host, "copy_curl")
    assert copied == ["TEXT-copy_curl"]
    assert host.notices[-1][0] == "Copied as curl"

    monkeypatch.setattr("pentool.utils.copy_as.copy_to_clipboard", lambda text: False)
    await actions.do_copy_as(host, "copy_jwt")
    assert "Clipboard unavailable. jwt_tool:" in host.notices[-1][0]
    assert host.notices[-1][1]["severity"] == "warning"

    host.selected_parsed = None
    await actions.do_copy_as(host, "copy_curl")
    assert copied == ["TEXT-copy_curl"]


@pytest.mark.asyncio
async def test_save_request_txt_success_failure_and_empty_selection(monkeypatch) -> None:
    host = _Host()
    await actions.do_save_request_txt(host)
    assert host.notices[-1][0] == "No request selected"
    assert host.notices[-1][1]["severity"] == "warning"

    host.selected_parsed = ParsedRequest(method="GET", url="https://example.com/", headers={}, body="")
    saved: list[tuple] = []
    monkeypatch.setattr("os.path.expanduser", lambda path: "/tmp/request.txt")
    monkeypatch.setattr("pentool.utils.copy_as.save_request_txt", lambda parsed, path: saved.append((parsed, path)))
    await actions.do_save_request_txt(host)
    assert saved and saved[0][1] == "/tmp/request.txt"
    assert host.notices[-1][0] == "Saved to /tmp/request.txt"

    warnings: list[tuple] = []
    monkeypatch.setattr(actions.logger, "warning", lambda msg, *a, **k: warnings.append((msg, k)))
    monkeypatch.setattr(
        "pentool.utils.copy_as.save_request_txt",
        lambda parsed, path: (_ for _ in ()).throw(OSError("disk full")),
    )
    await actions.do_save_request_txt(host)
    assert warnings and warnings[0][0] == "proxy: request not saved to file"
    assert warnings[0][1]["exc_info"] is True
    assert host.notices[-1][0] == "Save failed: disk full"
    assert host.notices[-1][1]["severity"] == "error"


@pytest.mark.asyncio
async def test_get_selected_parsed_and_delete_selected(monkeypatch) -> None:
    host = _Host()
    assert await actions.get_selected_parsed(host) is None
    service = _Service()
    service.entries[7] = _entry()
    host._proxy_service = service
    host._selected_req_id = 7
    parsed = await actions.get_selected_parsed(host)
    assert parsed.url == "https://api.example.com/v1/items?debug=1"
    assert parsed.method == "POST" and parsed.body == '{"a": 1}'

    host._http.filters = "filter"
    host.events.clear()
    await actions.do_delete_selected(host)
    assert service.deleted == [7]
    assert host._selected_req_id is None
    assert ("reload_table", "filter") in host.events

    host._selected_req_id = 9
    service.delete_error = RuntimeError("locked")
    errors: list[tuple] = []
    monkeypatch.setattr(actions.logger, "error", lambda msg, *a, **k: errors.append((msg, a, k)))
    await actions.do_delete_selected(host)
    assert errors and errors[0][0] == "Delete failed: %s" and errors[0][2].get("exc_info") is True
    assert host._selected_req_id == 9


@pytest.mark.asyncio
async def test_scope_action_for_selected_updates_proxy_and_config(monkeypatch, tmp_path) -> None:
    host = _Host()
    host._selected_req_id = 7
    scope_calls: list[list[str]] = []
    proxy = SimpleNamespace(scope=[], is_in_scope=lambda h: h in proxy.scope)

    def _set_scope(values: list[str]) -> None:
        scope_calls.append(list(values))
        proxy.scope[:] = values

    proxy.set_scope = _set_scope
    host.proxy = proxy
    service = _Service()
    service.entries[7] = _entry()
    host._proxy_service = service

    cfg = SimpleNamespace(scope=[], save=lambda: host.events.append(("cfg_save",)))
    monkeypatch.setattr("pentool.core.config.get_config", lambda: cfg)
    filter_bar = SimpleNamespace(
        query_one=lambda selector, cls=None: SimpleNamespace(
            remove_class=lambda name: host.events.append(("btn_remove", name)),
            add_class=lambda name: host.events.append(("btn_add", name)),
        )
    )
    host.widgets["#filter-bar"] = filter_bar

    await actions.do_scope_action(host, True)
    assert scope_calls == [["api.example.com"]]
    assert cfg.scope == ["api.example.com"]
    assert ("btn_remove", "disabled") in host.events
    assert ("sync_target_scope", "api.example.com", True) in host.events
    assert host.notices[-1][0] == "★ api.example.com added to scope"

    await actions.do_scope_action(host, True)
    assert host.notices[-1][0] == "api.example.com is already in scope"

    await actions.do_scope_action(host, False)
    assert host.proxy.scope == []
    assert ("btn_add", "disabled") in host.events
    assert ("sync_target_scope", "api.example.com", False) in host.events
    assert host.notices[-1][0] == "api.example.com removed from scope"

    await actions.do_scope_action(host, False)
    assert host.notices[-1][0] == "api.example.com is not in scope"

    assert host._selected_req_id is not None
    await actions.do_scope_action(host, True)
    assert scope_calls[-1] == ["api.example.com"]

    host._proxy_service = _Service(ready=False)
    await actions.do_scope_action(host, True)


@pytest.mark.asyncio
async def test_scope_action_handles_config_and_filter_errors(monkeypatch) -> None:
    host = _Host()
    host._selected_req_id = 7
    host.proxy = SimpleNamespace(scope=[], set_scope=lambda values: None)
    host._proxy_service = _Service()
    host._proxy_service.entries[7] = _entry()
    warnings: list[tuple] = []
    debug: list[tuple] = []
    monkeypatch.setattr(actions.logger, "warning", lambda msg, *a, **k: warnings.append((msg, k)))
    monkeypatch.setattr(actions.logger, "debug", lambda msg, *a, **k: debug.append((msg, k)))
    monkeypatch.setattr("pentool.core.config.get_config", lambda: (_ for _ in ()).throw(RuntimeError("cfg broken")))

    await actions.do_scope_action(host, True)
    assert warnings and "_do_scope_action: failed to save scope to config" in str(warnings[0][0])
    assert debug and "scope button not synced" in str(debug[0][0])


def test_sync_target_host_scope_posts_message() -> None:
    host = _Host()
    actions.sync_target_host_scope(host, "example.com", True)
    assert len(host.app.posted) == 1 and isinstance(host.app.posted[0], SyncScopeToTarget)
    assert host.app.posted[0].host == "example.com" and host.app.posted[0].in_scope is True


# ── context menu wiring ──────────────────────────────────────────────────────


def test_context_menu_selection_and_requests(monkeypatch) -> None:
    host = _Host()
    host._http.rows = [{"id": 11}, {"id": 12}]
    host.widgets["#request-list"] = SimpleNamespace(cursor_row=1, region=SimpleNamespace(x=0, y=0))
    actions.on_proxy_data_table_context_menu_request(host, _Event(screen_x=4, screen_y=5))
    assert host._selected_req_id == 12
    assert host.events[-1] == ("open_context_menu", 4, 5)

    host._http.rows = []
    actions.on_proxy_data_table_context_menu_request(host, _Event(screen_x=6, screen_y=7))
    assert host.events[-1] == ("open_context_menu", 6, 7)

    host.events.clear()
    actions.on_base_http_widget_context_menu_request(host, _Event(screen_x=2, screen_y=3))
    assert host.events[-1] == ("cm_text", 2, 3)


def test_on_mouse_down_routes_text_panel_table_and_outside(monkeypatch) -> None:
    host = _Host()
    text_widget = SimpleNamespace(id="req-panel")
    event = _Event(button=3, ctrl=False, widget=text_widget, screen_x=1, screen_y=2)
    actions.on_mouse_down(host, event)
    assert host.events[-1] == ("cm_text", 1, 2)
    assert event.stop_calls == 1

    ignored = _Event(button=1, ctrl=False, widget=text_widget, screen_x=1, screen_y=2)
    actions.on_mouse_down(host, ignored)
    assert ignored.stop_calls == 0

    table = SimpleNamespace(cursor_row=0)
    host.widgets["#request-list"] = table
    host.events.clear()
    table_child = SimpleNamespace(id="cell", parent=table)
    table_event = _Event(button=1, ctrl=True, widget=table_child, screen_x=1, screen_y=2)
    actions.on_mouse_down(host, table_event)
    assert host.events == [] and table_event.stop_calls == 0

    outside = SimpleNamespace(id="other", parent=None)
    outside_event = _Event(button=3, ctrl=False, widget=outside, screen_x=8, screen_y=9)
    actions.on_mouse_down(host, outside_event)
    assert host.events[-1] == ("open_context_menu", 8, 9)
    assert outside_event.stop_calls == 1

    debug: list[tuple] = []
    monkeypatch.setattr(actions.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))
    host.widgets.clear()
    missing_event = _Event(button=3, ctrl=False, widget=outside, screen_x=1, screen_y=1)
    actions.on_mouse_down(host, missing_event)
    assert debug and "click source not resolved" in str(debug[0][0])
    assert missing_event.stop_calls == 1


def test_on_click_double_click_selects_row(monkeypatch) -> None:
    host = _Host()
    host.widgets["#request-list"] = SimpleNamespace(cursor_row=3)
    actions.on_click(host, _Event(chain=1))
    assert host.paint_marks == {}

    actions.on_click(host, _Event(chain=2))
    assert host.paint_marks["select_row"] == 3

    debug: list[tuple] = []
    monkeypatch.setattr(actions.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))
    host.widgets.clear()
    actions.on_click(host, _Event(chain=2))
    assert debug and "double-click did not open row details" in str(debug[0][0])


def test_open_context_menu_items_for_scope_states() -> None:
    host = _Host()
    host._selected_host = ""
    host.proxy = SimpleNamespace(scope=[], is_in_scope=lambda h: False)
    actions.open_context_menu(host, 10, 20)
    items, x, y, callback = host.app.menus[-1]
    assert (x, y) == (10, 20)
    assert callback == host._on_ctx_action
    assert ("add_scope", "Add to Scope") in items
    assert ("delete_req", "Delete") in items

    host._selected_host = "example.com"
    host.proxy = SimpleNamespace(scope=["other.com"], is_in_scope=lambda h: False)
    actions.open_context_menu(host, 1, 2)
    items = host.app.menus[-1][0]
    assert ("add_scope", "Add example.com to Scope") in items

    host.proxy = SimpleNamespace(scope=["other.com"], is_in_scope=lambda h: True)
    actions.open_context_menu(host, 1, 2)
    items = host.app.menus[-1][0]
    assert ("remove_scope", "Remove example.com from Scope") in items

    host.proxy = SimpleNamespace(scope=[], is_in_scope=lambda h: True)
    actions.open_context_menu(host, 1, 2)
    items = host.app.menus[-1][0]
    assert ("add_scope", "Add to Scope") in items


def test_cm_get_raw_request_prefers_panels_then_entry(monkeypatch) -> None:
    host = _Host()
    host._rendered_entry = _entry()
    debug: list[tuple] = []
    monkeypatch.setattr(actions.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))

    assert actions.cm_get_raw_request(host) == actions.raw_request_from_entry(_entry())
    assert debug and "detail panel" in str(debug[0][0])
    assert debug[0][1][0] == "#req-editor"

    host.widgets["#req-editor"] = SimpleNamespace(content_mounted=True, get_text=lambda: "GET / HTTP/1.1\r\n")
    assert actions.cm_get_raw_request(host) == "GET / HTTP/1.1\r\n"

    host.widgets["#req-editor"] = SimpleNamespace(content_mounted=False, get_text=lambda: "ignored")
    host.widgets["#ws-req-editor"] = SimpleNamespace(content_mounted=True, get_text=lambda: "  ")
    assert actions.cm_get_raw_request(host) == actions.raw_request_from_entry(_entry())

    host._rendered_entry = None
    assert actions.cm_get_raw_request(host) == ""


def test_get_selected_host_sync_uses_cursor_then_selected_id(monkeypatch) -> None:
    host = _Host()
    host._http.rows = [{"id": 1, "host": "cursor.test"}, {"id": 2, "host": "second.test"}]
    host.widgets["#request-list"] = SimpleNamespace(cursor_row=0)
    assert actions.get_selected_host_sync(host) == "cursor.test"

    host.widgets["#request-list"] = SimpleNamespace(cursor_row=5)
    host._selected_req_id = 2
    assert actions.get_selected_host_sync(host) == "second.test"

    host._selected_req_id = 99
    assert actions.get_selected_host_sync(host) == ""

    debug: list[tuple] = []
    monkeypatch.setattr(actions.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))
    host.widgets.clear()
    host._selected_req_id = 1
    assert actions.get_selected_host_sync(host) == "cursor.test"
    assert debug and "host by cursor row unavailable" in str(debug[0][0])


def test_on_ctx_action_dispatches_all_actions(monkeypatch) -> None:
    host = _Host()
    host._selected_host = "scan.test"
    actions.on_ctx_action(host, "send_repeater")
    actions.on_ctx_action(host, "send_intruder")
    actions.on_ctx_action(host, "send_decoder")
    actions.on_ctx_action(host, "send_scanner")
    actions.on_ctx_action(host, "mark_req")
    actions.on_ctx_action(host, "edit_comment")
    actions.on_ctx_action(host, "add_scope")
    actions.on_ctx_action(host, "remove_scope")
    for action in ("copy_curl", "copy_ffuf", "copy_sqlmap", "copy_nmap", "copy_jwt"):
        actions.on_ctx_action(host, action)
    actions.on_ctx_action(host, "save_req_txt")
    actions.on_ctx_action(host, "delete_req")
    actions.on_ctx_action(host, "unknown")

    assert ("action_send_to_repeater",) in host.events
    assert ("send_to_intruder",) in host.events
    assert host.app.switched == ["decoder"]
    assert any(isinstance(m, SendHostToScanner) and m.host == "scan.test" for m in host.app.posted)
    assert ("mark_dialog",) in host.events and ("comment_dialog",) in host.events
    assert ("scope_action_for_selected", True) in host.events
    assert ("scope_action_for_selected", False) in host.events
    for action in ("copy_curl", "copy_ffuf", "copy_sqlmap", "copy_nmap", "copy_jwt"):
        assert ("copy_as", action) in host.events
    assert ("save_request_txt",) in host.events
    assert ("delete_selected_request",) in host.events


def test_on_context_menu_item_selected_forwards_action() -> None:
    host = _Host()
    actions.on_context_menu_item_selected(host, SimpleNamespace(action="mark_req"))
    assert host.events[-1] == ("ctx_action", "mark_req")


# ── mark / comment ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_mark_dialog_and_request_update_cache_and_notify(monkeypatch) -> None:
    host = _Host()
    actions.mark_dialog(host)
    assert host.app.pushed == []

    host._selected_req_id = 7
    pushed_screens: list[tuple] = []
    monkeypatch.setattr("pentool.tui.dialogs.color_pick.ColorPickScreen", lambda: object())
    host.app.push_screen = lambda screen, callback=None: pushed_screens.append((screen, callback))  # type: ignore[method-assign]
    actions.mark_dialog(host)
    assert len(pushed_screens) == 1
    callback = pushed_screens[0][1]
    callback(None)
    callback("red")
    assert (7, "red") in host.paint_marks

    service = _Service()
    host._proxy_service = service
    host._http.rows = [{"id": 7}, {"id": 8}]
    host._http.filters = "spec"
    await actions.mark_request(host, 7, "red")
    assert service.colors == [(7, "red")] and service.tags == [(7, "red")]
    assert host._http.rows[0]["color"] == "red" and host._http.rows[0]["tags"] == "red"
    assert host.notified[-1] == ("Marked: 🔴 Red", {"timeout": 2})
    assert ("reload_table", "spec") in host.events

    await actions.mark_request(host, 7, "")
    assert host.notified[-1] == ("Mark cleared", {"timeout": 2})

    errors: list[tuple] = []
    monkeypatch.setattr(actions.logger, "error", lambda msg, *a, **k: errors.append((msg, k)))
    service.update_color = lambda request_id, color: (_ for _ in ()).throw(RuntimeError("db down"))
    await actions.mark_request(host, 7, "red")
    assert errors and errors[0][0] == "Failed to mark request: %s"
    assert errors[0][1]["exc_info"] is True


def test_comment_dialog_selects_tab_and_saves_comment(monkeypatch) -> None:
    host = _Host()
    host.widgets["__tabs__"] = SimpleNamespace(active="tab-http-history")

    def _query(selector: str, expect: type | None = None):  # noqa: ANN202
        from textual.widgets import TabbedContent

        if selector is TabbedContent or expect is TabbedContent:
            return host.widgets["__tabs__"]
        raise NoMatches(selector)

    host.query_one = _query  # type: ignore[method-assign]

    actions.comment_dialog(host)
    assert host.app.pushed == []

    host._selected_req_id = 7
    host._current_comment = "old"
    host._selected_ws_req_id = 8
    pushed: list[tuple] = []
    host.app.push_screen = lambda screen, callback=None: pushed.append((screen, callback))  # type: ignore[method-assign]
    actions.comment_dialog(host, initial_comment="override")
    assert len(pushed) == 1
    callback = pushed[0][1]
    callback(None)
    callback("new comment")
    assert (7, "new comment") in host.paint_marks

    host.widgets["__tabs__"] = SimpleNamespace(active="tab-ws-history")
    actions.comment_dialog(host)
    callback = pushed[-1][1]
    callback("ws comment")
    assert (8, "ws comment") in host.paint_marks

    host.query_one = lambda *a, **k: SimpleNamespace(active="tab-ws-history")  # type: ignore[method-assign]
    host._selected_ws_req_id = None
    host._selected_req_id = None
    actions.comment_dialog(host)
    assert len(pushed) == 2


@pytest.mark.asyncio
async def test_save_comment_updates_cache_and_logs_errors(monkeypatch) -> None:
    host = _Host()
    service = _Service()
    host._proxy_service = service
    host._selected_req_id = 7
    host._http.rows = [{"id": 7}, {"id": 8}]
    host._http.filters = "spec"
    infos: list[tuple] = []
    monkeypatch.setattr(actions.logger, "info", lambda msg, *a: infos.append((msg, a)))

    await actions.save_comment(host, 7, "hello")
    assert service.comments == [(7, "hello")]
    assert host._current_comment == "hello"
    assert host._http.rows[0]["comment"] == "hello"
    assert ("reload_table", "spec") in host.events
    assert host.notices[-1][0] == "Comment saved"
    assert infos and "Comment saved for request" in str(infos[0][0])

    await actions.save_comment(host, 8, "")
    assert host.notices[-1][0] == "Comment cleared"

    errors: list[tuple] = []
    monkeypatch.setattr(actions.logger, "error", lambda msg, *a, **k: errors.append((msg, k)))
    service.update_comment = lambda request_id, comment: (_ for _ in ()).throw(RuntimeError("db down"))
    await actions.save_comment(host, 7, "boom")
    assert errors and errors[0][0] == "proxy: comment not saved"
    assert errors[0][1]["exc_info"] is True


# ── text-panel detection ─────────────────────────────────────────────────────


def test_is_in_text_panel_checks_ids_and_httpview(monkeypatch) -> None:
    host = _Host()
    assert actions.is_in_text_panel(host, SimpleNamespace(id="other", parent=None)) is False
    assert actions.is_in_text_panel(host, SimpleNamespace(id="req-panel", parent=None)) is True

    class _FakeHttpView:
        pass

    monkeypatch.setattr("pentool.tui.widgets.request_editor.HttpView", _FakeHttpView)
    node = _FakeHttpView()
    node.id = None
    node.parent = None
    assert actions.is_in_text_panel(host, node) is True

    debug: list[tuple] = []
    monkeypatch.setattr(actions.logger, "debug", lambda msg, *a, **k: debug.append((msg, k)))

    class _BrokenWidget:
        @property
        def id(self):  # noqa: ANN202
            raise RuntimeError("no id")

    assert actions.is_in_text_panel(host, _BrokenWidget()) is False
    assert debug and "_is_in_text_panel failed" in str(debug[0][0])
    assert debug[0][1]["exc_info"] is True


# ── screen delegates ─────────────────────────────────────────────────────────


def test_screen_keeps_thin_delegates_and_handler_names(monkeypatch) -> None:
    assert ProxyScreen._TEXT_PANEL_IDS is actions.TEXT_PANEL_IDS
    assert ProxyScreen._COLOR_OPTIONS is actions.COLOR_OPTIONS

    calls: list[tuple] = []

    def _record(name):
        def _fn(host, *args):  # noqa: ANN001, ANN202
            calls.append((name, host, args))
            return f"result:{name}"

        return _fn

    names = (
        "show_context_menu_at_cursor",
        "action_send_to_repeater",
        "action_copy_url",
        "action_open_in_browser",
        "action_context_menu",
        "action_send_to_scanner",
        "action_hide_detail",
        "send_to_intruder",
        "auto_add_host_to_target",
        "open_in_lightpanda",
        "copy_selected_url",
        "copy_as",
        "open_in_browser",
        "save_request_txt",
        "delete_selected_request",
        "get_selected_host_sync",
        "is_in_text_panel",
        "on_proxy_data_table_context_menu_request",
        "on_base_http_widget_context_menu_request",
        "on_mouse_down",
        "on_click",
        "open_context_menu",
        "cm_get_raw_request",
        "on_ctx_action",
        "scope_action_for_selected",
        "sync_target_host_scope",
        "mark_dialog",
        "comment_dialog",
        "on_context_menu_item_selected",
    )
    for name in names:
        monkeypatch.setattr(actions, name, _record(name))

    def _record_async(name):
        async def _fn(host, *args):  # noqa: ANN001, ANN202
            calls.append((name, host, args))
            return f"result:{name}"

        return _fn

    async_names = (
        "do_send_to",
        "do_lightpanda",
        "do_copy_url",
        "get_selected_parsed",
        "do_copy_as",
        "do_open_in_browser",
        "do_save_request_txt",
        "do_delete_selected",
        "do_scope_action",
        "mark_request",
        "save_comment",
    )
    for name in async_names:
        monkeypatch.setattr(actions, name, _record_async(name))

    host = object.__new__(ProxyScreen)
    ProxyScreen._show_context_menu_at_cursor(host)
    ProxyScreen.action_send_to_repeater(host)
    ProxyScreen.action_copy_url(host)
    ProxyScreen.action_open_in_browser(host)
    ProxyScreen.action_context_menu(host)
    ProxyScreen.action_send_to_scanner(host)
    ProxyScreen.action_hide_detail(host)
    ProxyScreen._send_to_intruder(host)
    ProxyScreen._auto_add_host_to_target(host, "http://x/")
    ProxyScreen._open_in_lightpanda(host)
    ProxyScreen._copy_selected_url(host)
    ProxyScreen._copy_as(host, "copy_curl")
    ProxyScreen._open_in_browser(host)
    ProxyScreen._save_request_txt(host)
    ProxyScreen._delete_selected_request(host)
    ProxyScreen._scope_action_for_selected(host, True)
    ProxyScreen._sync_target_host_scope(host, "example.com", True)
    ProxyScreen._comment_dialog(host)
    assert ProxyScreen._get_selected_host_sync(host) == "result:get_selected_host_sync"
    assert ProxyScreen._is_in_text_panel(host, "w") == "result:is_in_text_panel"
    ProxyScreen._open_context_menu(host, 1, 2)
    assert ProxyScreen._cm_get_raw_request(host) == "result:cm_get_raw_request"
    ProxyScreen._on_ctx_action(host, "x")
    ProxyScreen._mark_dialog(host)
    assert ProxyScreen.on_mouse_down(host, "ev") is None
    assert ProxyScreen.on_click(host, "ev") is None
    assert ProxyScreen.on_proxy_data_table_context_menu_request(host, "ev") is None
    assert ProxyScreen.on__base_http_widget_context_menu_request(host, "ev") is None
    assert ProxyScreen.on_context_menu_item_selected(host, "ev") is None

    asyncio.run(ProxyScreen._do_send_to(host, "repeater"))
    asyncio.run(ProxyScreen._do_lightpanda(host))
    asyncio.run(ProxyScreen._do_copy_url(host))
    asyncio.run(ProxyScreen._get_selected_parsed(host))
    asyncio.run(ProxyScreen._do_copy_as(host, "copy_curl"))
    asyncio.run(ProxyScreen._do_open_in_browser(host))
    asyncio.run(ProxyScreen._do_save_request_txt(host))
    asyncio.run(ProxyScreen._do_delete_selected(host))
    asyncio.run(ProxyScreen._do_scope_action(host, True))
    asyncio.run(ProxyScreen._mark_request(host, 1, "red"))
    asyncio.run(ProxyScreen._save_comment(host, 1, "note"))

    recorded = {name for name, _h, _args in calls}
    assert recorded == set(names) | set(async_names)
    assert all(call_host is host for _name, call_host, _args in calls)
    assert "_show_context_menu_at_cursor" in ProxyScreen.__dict__
    for handler in (
        "on_mouse_down",
        "on_click",
        "on_proxy_data_table_context_menu_request",
        "on__base_http_widget_context_menu_request",
        "on_context_menu_item_selected",
    ):
        assert handler in ProxyScreen.__dict__, f"{handler} must stay directly on ProxyScreen for Textual dispatch"
