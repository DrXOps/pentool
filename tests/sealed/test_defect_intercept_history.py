"""Sealed acceptance tests for DEFECT-INTERCEPT-1: intercept history semantics (S2, S3)
and the last-tab guard (S6), plus the DEFECT-INTERCEPT-2 addendum (SPEC §12):
daemon IPC `was_modified` flag (D1) and the late-mounted intercept editor (D2).

SPEC: pentool/develop/specs/DEFECT-INTERCEPT-HISTORY.md (sections 5, 6, 8.1, 12).

Contract under test:
- `InterceptedRequest.was_modified` is False for a fresh request and True after the user
  edited it and Forward was called; the flag survives to_dict/from_dict and the daemon
  and client event boundary, and update_request sets the `edited` column to 1.
- `HttpStorage.update_request(row_id, req)` persists edited request columns only, is a
  silent no-op for a missing row, and round-trips large bodies through `request_body_ref`.
- `ProxyService.update_request` is a no-op while storage is not ready.
- A forwarded edited intercepted request reaches history with the edited body (same row
  id, one row); an unedited forward never calls `update_request`; a dropped request
  leaves no history row, including when Drop races the capture INSERT.
- When the Intercept body mounts late the editor is painted with the waiting request, a
  placeholder/previous text is never forwarded as an edit, and editing after the late
  mount still updates history.
- Closing the last Repeater/Intruder tab keeps it open and active and notifies
  `Cannot close the last tab` with severity `warning` via `screen.notify_user`;
  `TabbedContentPanel` exposes `min_tabs` and `can_close_tab`.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from textual import on
from textual.app import App, ComposeResult
from textual.widgets import Label
from textual.widgets._toast import Toast

from pentool.core.event_bus import get_event_bus, reset_event_bus
from pentool.core.events import ProxyRequestCaptured, ProxyRequestCompleted
from pentool.modules.proxy import ProxyServer
from pentool.proxy.client import ProxyClient
from pentool.proxy.daemon import ProxyDaemon
from pentool.services.proxy_service import ProxyService
from pentool.storage.http_storage import HttpStorage
from pentool.storage.large_body_handler import THRESHOLD, LargeBodyHandler
from pentool.tui.app import PentoolApp
from pentool.tui.screens.intruder.screen import IntruderScreen
from pentool.tui.screens.repeater.screen import RepeaterScreen
from pentool.tui.widgets.content_panel import ContentPanel
from pentool.tui.widgets.tab_panel import TabbedContentPanel
from pentool.utils.intercepted_request import InterceptedRequest
from pentool.utils.parser import ParsedRequest, ParsedResponse, parse_http_request

REPO_ROOT = Path(__file__).resolve().parents[2]
LAST_TAB_MESSAGE = "Cannot close the last tab"


# ── Offline boundaries for Pilot runs (mirrors tests/e2e/conftest.py) ─────────


@pytest.fixture(autouse=True)
def _offline_tui_boundaries(monkeypatch, tmp_path):
    """Keep Pilot runs offline and isolated: no CA keygen, no update HTTP, no signal
    handlers, no background sqlite connections, no project-DB tab restore."""
    from pentool.core.config import Config, override_config
    from pentool.core.updater import UpdateInfo

    async def _instant_update_check(*args, **kwargs):
        return UpdateInfo(has_update=False, latest_version="0.0.0", url="")

    async def _noop_init_storage(self):
        self._storage_ready = False

    async def _noop_ensure_open(self):
        return False

    cfg = Config(
        db_path=str(tmp_path / "sealed.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19097,
        check_updates=False,
        recent_projects=[],
    )
    with override_config(cfg):
        monkeypatch.setattr(
            "pentool.utils.cert.load_or_create_ca",
            lambda *args, **kwargs: ("/tmp/fake_ca.crt", "/tmp/fake_ca.key"),
        )
        monkeypatch.setattr("pentool.core.updater.check_update_async", _instant_update_check)
        monkeypatch.setattr("pentool.tui.app.PentoolApp._setup_signal_handlers", lambda self: None)
        monkeypatch.setattr("pentool.services.proxy_service.ProxyService.init_storage", _noop_init_storage)
        monkeypatch.setattr(
            "pentool.storage.base_sqlite_storage.BaseSqliteStorage.ensure_open",
            _noop_ensure_open,
        )
        yield


# ── Shared helpers ────────────────────────────────────────────────────────────


def _new_request(req_id: str, method: str, url: str, body: str = "") -> InterceptedRequest:
    return InterceptedRequest(
        id=req_id,
        method=method,
        url=url,
        headers={"Host": "target.test", "Content-Type": "application/x-www-form-urlencoded"},
        body=body,
        timestamp=datetime.now(timezone.utc),
        state="waiting",
    )


def _parsed(method: str, url: str, body: str = "", headers: dict | None = None) -> ParsedRequest:
    return ParsedRequest(
        method=method,
        url=url,
        headers=headers or {"Host": "target.test"},
        body=body,
    )


def _emit_from_proxy_thread(event) -> threading.Thread:
    """Emit an EventBus event from a separate thread, like the proxy worker does."""
    thread = threading.Thread(target=get_event_bus().emit, args=(event,), daemon=True)
    thread.start()
    return thread


async def _settle(pilot, frames: int = 60, until=None) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause()


def _header_button(app, action: str):
    for button in app.query(".hdr-state, .hdr-act"):
        if getattr(button, "data_action", "") == action and button.display:
            return button
    raise AssertionError(f"no visible header button for action {action!r}")


def _toast_texts(toast) -> list[str]:
    """Return the rendered message text of a Toast (Textual 8.2.8 renders it via Static.render())."""
    texts: list[str] = []
    rendered = toast.render()
    if isinstance(rendered, str):
        texts.append(rendered)
    else:
        plain = getattr(rendered, "plain", None)
        texts.append(str(plain if plain is not None else rendered))
    texts.extend(str(label.render()) for label in toast.query(Label))
    return texts


def _warning_toast_texts(app) -> list[str]:
    texts: list[str] = []
    for toast in app.query(Toast):
        if "-warning" in toast.classes:
            texts.extend(_toast_texts(toast))
    return texts


def _spy_notify_user(screen, monkeypatch) -> list[tuple[str, dict]]:
    """Record notify_user calls and forward to the real method so toasts still mount."""
    notes: list[tuple[str, dict]] = []
    original = screen.notify_user

    def spy(message, **kwargs):
        notes.append((str(message), dict(kwargs)))
        return original(message, **kwargs)

    monkeypatch.setattr(screen, "notify_user", spy)
    return notes


# ── S2 / S3 Pilot helpers ─────────────────────────────────────────────────────


async def _open_intercept_tab(pilot):
    from pentool.tui.screens.proxy.screen import ProxyScreen

    pilot.app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("P")
    screen = None
    for _ in range(120):
        await pilot.pause()
        hits = pilot.app.query(ProxyScreen)
        if hits:
            screen = hits.first()
            break
    assert screen is not None, "ProxyScreen did not mount after the P hotkey"
    await pilot.click("#hdr-tab-1")
    await _settle(pilot, 200, until=lambda: bool(pilot.app.query("#intercept-panel")))
    assert pilot.app.query("#intercept-panel"), "the Intercept tab body did not mount"
    return screen


async def _setup_intercept(app, pilot, monkeypatch, tmp_path, server: ProxyServer):
    """Open the Intercept tab, mock only the proxy boundary, wire a real HttpStorage."""
    screen = await _open_intercept_tab(pilot)
    proxy = app._proxy
    assert proxy is not None, "the app did not construct a proxy facade"
    monkeypatch.setattr(type(proxy), "is_running", property(lambda _self: True))
    forwarded: list[tuple[str, str | None]] = []
    dropped: list[str] = []

    def fake_forward(request_id, modified=None):
        forwarded.append((request_id, modified))
        server.forward(request_id, modified_raw=modified)

    monkeypatch.setattr(proxy, "forward", fake_forward)
    monkeypatch.setattr(proxy, "drop", lambda request_id: dropped.append(request_id))

    await pilot.click(_header_button(app, "intercept"))
    await _settle(pilot, 30, until=lambda: bool(app._proxy.intercept_enabled))
    assert app._proxy.intercept_enabled is True, "the header toggle did not enable Intercept"

    service = app._proxy_service
    await service._storage.init_db(str(tmp_path / "proxy.db"))
    service._storage_ready = True
    return screen, service, forwarded, dropped


async def _emit_capture(app, pilot, req: InterceptedRequest) -> None:
    emitter = _emit_from_proxy_thread(
        ProxyRequestCaptured(
            source="proxy",
            request_id=req.id,
            method=req.method,
            url=req.url,
            host="target.test",
            request=req,
        )
    )
    await _settle(pilot, 200, until=lambda: not emitter.is_alive())
    emitter.join(timeout=2)
    assert not emitter.is_alive(), "EventBus emit thread did not finish"


async def _capture_active(app, pilot, screen, req: InterceptedRequest) -> None:
    await _emit_capture(app, pilot, req)
    await _settle(
        pilot,
        300,
        until=lambda: screen._intercept_req is req and bool(app.query("#intercept-panel")),
    )
    assert screen._intercept_req is req, "the intercepted request is not shown in the Intercept tab"


async def _wait_history(service, pilot, predicate, frames: int = 200) -> list[dict]:
    history: list[dict] = []
    for _ in range(frames):
        await pilot.pause()
        history = await service.get_history(limit=20)
        if predicate(history):
            return history
    return history


# ── Panel / screen helpers for S6 ─────────────────────────────────────────────


@dataclass
class _PanelTabState:
    tab_id: str = ""
    name: str = ""
    tab_uid: str = ""


async def _open_repeater(pilot) -> RepeaterScreen:
    app = pilot.app
    app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("R")
    screen = None
    for _ in range(150):
        await pilot.pause()
        hits = app.query(RepeaterScreen)
        if hits:
            screen = hits.first()
            break
    assert screen is not None, "RepeaterScreen did not mount after the R hotkey"
    await _settle(
        pilot,
        150,
        until=lambda: screen._tabs_panel.tab_count >= 1 and screen._tabs_panel.active_tab_id is not None,
    )
    assert screen._tabs_panel.tab_count == 1, "Repeater did not start with exactly one tab"
    return screen


async def _open_intruder(pilot) -> IntruderScreen:
    app = pilot.app
    app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("I")
    screen = None
    for _ in range(150):
        await pilot.pause()
        hits = app.query(IntruderScreen)
        if hits:
            screen = hits.first()
            break
    assert screen is not None, "IntruderScreen did not mount after the I hotkey"
    await _settle(
        pilot,
        150,
        until=lambda: screen._tc_panel.tab_count >= 1 and screen._tc_panel.active_tab_id is not None,
    )
    assert screen._tc_panel.tab_count == 1, "Intruder did not start with exactly one tab"
    return screen


# ── API-level contracts (backend) ─────────────────────────────────────────────


def test_was_modified_flag() -> None:
    """was_modified is False on capture, True after forward(id, raw); parsing is unchanged."""
    server = ProxyServer()
    req = _new_request("wm-1", "POST", "http://target.test/login", body="user=alice")
    assert req.was_modified is False, "a freshly captured request must not be marked modified"
    parsed_before = req.to_parsed_request()
    assert parsed_before.method == "POST"
    assert "target.test/login" in parsed_before.url
    assert parsed_before.body == "user=alice"

    server._add_request(req)
    server.forward(
        "wm-1",
        modified_raw="POST /login HTTP/1.1\r\nHost: target.test\r\n\r\nuser=admin&role=admin",
    )
    assert req.was_modified is True, "forward(id, raw) must mark the request as modified"
    parsed_after = req.to_parsed_request()
    assert parsed_after.method == "POST"
    assert "target.test/login" in parsed_after.url


async def test_storage_update_request_rewrites_request_columns(http_storage: HttpStorage) -> None:
    """update_request rewrites the request columns only; response status stays NULL."""
    original = _parsed(
        "POST",
        "http://target.test/login",
        body="user=alice",
        headers={"Host": "target.test", "Content-Type": "application/x-www-form-urlencoded"},
    )
    row_id = await http_storage.add_request(original)
    assert isinstance(row_id, int)

    edited = _parsed(
        "POST",
        "http://target.test/login?next=/admin",
        body="user=admin&role=admin",
        headers={"Host": "target.test", "X-Edited": "1"},
    )
    await http_storage.update_request(row_id, edited)

    entry = await http_storage.get_full_entry(row_id)
    assert entry is not None, "update_request must not delete the row"
    assert entry["request_body"] == "user=admin&role=admin", "the edited body was not persisted"
    assert "user=alice" not in (entry.get("request_body") or ""), "the original body survived the update"
    assert entry["method"] == "POST"
    assert entry["url"] == "http://target.test/login?next=/admin"
    assert entry["host"] == "target.test"
    headers = entry["request_headers"]
    assert isinstance(headers, dict), "request_headers must come back as a dict"
    assert headers.get("X-Edited") == "1", "the edited header was not persisted"
    assert entry["status_code"] is None, "update_request must not touch response columns"
    assert entry["id"] == row_id, "the row id changed"
    assert await http_storage.count() == 1, "update_request must not insert a row"


async def test_storage_update_request_missing_row_is_noop(http_storage: HttpStorage) -> None:
    """update_request on a missing row returns silently and creates no row."""
    edited = _parsed("POST", "http://target.test/ghost", body="x=1")
    await http_storage.update_request(999, edited)
    assert await http_storage.count() == 0, "update_request created a row for a missing id"
    assert await http_storage.get_full_entry(999) is None


async def test_storage_update_request_large_body_roundtrip(http_storage: HttpStorage, monkeypatch, tmp_path) -> None:
    """A body above THRESHOLD goes to disk; a later small body clears the ref and file."""
    monkeypatch.setattr(LargeBodyHandler, "BASE_DIR", tmp_path / "bodies")
    original = _parsed("POST", "http://target.test/upload", body="small")
    row_id = await http_storage.add_request(original)

    large_body = "A" * (THRESHOLD + 1024)
    big = _parsed("POST", "http://target.test/upload", body=large_body)
    await http_storage.update_request(row_id, big)

    entry = await http_storage.get_full_entry(row_id)
    assert entry is not None
    assert entry["request_body_ref"] is not None, "a >1 MB body must be stored via request_body_ref"
    assert entry["request_body"] == large_body, "get_full_entry must return the full edited large body"
    old_ref = entry["request_body_ref"]
    assert Path(old_ref).is_file(), f"the large-body file does not exist: {old_ref}"

    small = _parsed("POST", "http://target.test/upload", body="tiny body")
    await http_storage.update_request(row_id, small)

    entry2 = await http_storage.get_full_entry(row_id)
    assert entry2 is not None
    assert entry2["request_body_ref"] is None, "replacing a large body must clear request_body_ref"
    assert entry2["request_body"] == "tiny body"
    assert not Path(old_ref).exists(), "the superseded large-body file was not deleted"


async def test_service_update_request_noop_when_not_ready(tmp_path) -> None:
    """ProxyService.update_request does not touch storage while storage is not ready."""
    service = ProxyService(proxy_api=None, db_path=str(tmp_path / "svc.db"), event_bus=MagicMock())
    assert service.is_storage_ready() is False
    service._storage.update_request = AsyncMock()
    await service.update_request(1, MagicMock())
    service._storage.update_request.assert_not_called()


# ── S2 / S3 defect paths (Pilot) ──────────────────────────────────────────────


async def test_forward_persists_edited_body_in_history(monkeypatch, tmp_path) -> None:
    """S2: Forward of an edited intercepted request stores the edited body in history."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("sealed-s2", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)

        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1, f"captured request not stored: {history}"
        capture_id = history[0]["id"]

        panel = app.query_one("#intercept-panel", ContentPanel)
        editor = panel.content_widget
        original_text = editor.text
        assert "user=alice" in original_text, f"intercepted request not shown in editor: {original_text!r}"
        edited_text = original_text.replace("user=alice", "user=admin&role=admin")
        editor.load_text(edited_text)
        await pilot.pause()
        assert "user=admin&role=admin" in editor.text

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded, "Forward did not reach the proxy"
        forwarded_id, forwarded_raw = forwarded[0]
        assert forwarded_id == req.id
        assert forwarded_raw is not None, "Forward sent no modified request text"
        assert "user=admin&role=admin" in forwarded_raw
        assert "user=alice" not in forwarded_raw
        assert screen._intercept_req is None, "the forwarded request stayed in the Intercept tab"

        parsed = parse_http_request(forwarded_raw)
        req.method = parsed.method
        req.url = parsed.url
        req.headers = dict(parsed.headers)
        req.body = parsed.body
        req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        req.set_state("forwarded")
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)
        assert not done.is_alive()

        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected exactly one history row, got {history}"
        assert history[0]["id"] == capture_id, "Forward created a new row or changed the row id"

        entry = await service.get_full_entry(capture_id)
        assert entry is not None
        body = entry.get("request_body") or ""
        assert "user=admin&role=admin" in body, f"history kept the original request body: {body!r}"
        assert "user=alice" not in body, f"the original body leaked into history: {body!r}"
        assert entry.get("method") == "POST"
        assert str(entry.get("url", "")).endswith("/login")
        assert entry.get("status_code") == 200
        assert app._exception is None
        await service.close()


async def test_unedited_forward_does_not_call_update_request(monkeypatch, tmp_path) -> None:
    """An unedited Forward must not trigger an extra request-columns UPDATE."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("sealed-unedited", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1
        capture_id = history[0]["id"]

        update_calls: list[tuple] = []
        original_update = getattr(service, "update_request", None)
        if original_update is not None:

            async def spy_update(*args, **kwargs):
                update_calls.append((args, kwargs))
                return await original_update(*args, **kwargs)

            monkeypatch.setattr(service, "update_request", spy_update)

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded and forwarded[0][0] == req.id, "Forward did not reach the proxy"
        assert screen._intercept_req is None

        req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        req.set_state("forwarded")
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)

        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected one completed row, got {history}"
        assert history[0]["id"] == capture_id
        entry = await service.get_full_entry(capture_id)
        assert entry is not None and entry.get("status_code") == 200
        assert "user=alice" in (entry.get("request_body") or "")
        assert update_calls == [], f"update_request was called on an unedited forward: {update_calls}"
        assert app._exception is None
        await service.close()


async def test_special_toggle_after_edit_keeps_edit_on_forward(monkeypatch, tmp_path) -> None:
    """HIGH: editing the body then toggling Special ON must not discard the edit on Forward."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("sealed-special-on", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1, f"captured request not stored: {history}"
        capture_id = history[0]["id"]

        panel = app.query_one("#intercept-panel", ContentPanel)
        editor = panel.content_widget
        original_text = editor.text
        assert "user=alice" in original_text, f"intercepted request not shown in editor: {original_text!r}"
        edited_text = original_text.replace("user=alice", "user=admin&role=admin")
        editor.load_text(edited_text)
        await pilot.pause()
        assert "user=admin&role=admin" in editor.text

        await pilot.click(_header_button(app, "special"))
        await _settle(pilot, 30)

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded, "Forward did not reach the proxy"
        forwarded_id, forwarded_raw = forwarded[0]
        assert forwarded_id == req.id
        assert forwarded_raw is not None, (
            f"Forward sent no modified request text: the Special toggle discarded the edit (forwarded={forwarded[0]!r})"
        )
        assert "user=admin&role=admin" in forwarded_raw, (
            f"the forwarded request lost the edited body: {forwarded_raw!r}"
        )
        assert "user=alice" not in forwarded_raw, (
            f"the original body leaked into the forwarded request: {forwarded_raw!r}"
        )
        assert req.was_modified is True, "the edited request must report was_modified True after Forward"
        assert screen._intercept_req is None, "the forwarded request stayed in the Intercept tab"

        parsed = parse_http_request(forwarded_raw)
        req.method = parsed.method
        req.url = parsed.url
        req.headers = dict(parsed.headers)
        req.body = parsed.body
        req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        req.set_state("forwarded")
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)
        assert not done.is_alive()

        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected exactly one history row, got {history}"
        assert history[0]["id"] == capture_id, "Forward created a new row or changed the row id"
        entry = await service.get_full_entry(capture_id)
        assert entry is not None
        body = entry.get("request_body") or ""
        assert "user=admin&role=admin" in body, f"history kept the original request body: {body!r}"
        assert "user=alice" not in body, f"the original body leaked into history: {body!r}"
        assert entry.get("status_code") == 200
        assert app._exception is None
        await service.close()


async def test_special_on_off_toggle_after_edit_keeps_edit_on_forward(monkeypatch, tmp_path) -> None:
    """HIGH: editing the body then toggling Special ON then OFF must not discard the edit on Forward."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("sealed-special-on-off", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1, f"captured request not stored: {history}"
        capture_id = history[0]["id"]

        panel = app.query_one("#intercept-panel", ContentPanel)
        editor = panel.content_widget
        original_text = editor.text
        assert "user=alice" in original_text, f"intercepted request not shown in editor: {original_text!r}"
        edited_text = original_text.replace("user=alice", "user=admin&role=admin")
        editor.load_text(edited_text)
        await pilot.pause()
        assert "user=admin&role=admin" in editor.text

        await pilot.click(_header_button(app, "special"))
        await _settle(pilot, 30)
        await pilot.click(_header_button(app, "special"))
        await _settle(pilot, 30)

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded, "Forward did not reach the proxy"
        forwarded_id, forwarded_raw = forwarded[0]
        assert forwarded_id == req.id
        assert forwarded_raw is not None, (
            f"Forward sent no modified request text: the Special toggle discarded the edit (forwarded={forwarded[0]!r})"
        )
        assert "user=admin&role=admin" in forwarded_raw, (
            f"the forwarded request lost the edited body: {forwarded_raw!r}"
        )
        assert "user=alice" not in forwarded_raw, (
            f"the original body leaked into the forwarded request: {forwarded_raw!r}"
        )
        assert req.was_modified is True, "the edited request must report was_modified True after Forward"
        assert screen._intercept_req is None, "the forwarded request stayed in the Intercept tab"

        parsed = parse_http_request(forwarded_raw)
        req.method = parsed.method
        req.url = parsed.url
        req.headers = dict(parsed.headers)
        req.body = parsed.body
        req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        req.set_state("forwarded")
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)
        assert not done.is_alive()

        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected exactly one history row, got {history}"
        assert history[0]["id"] == capture_id, "Forward created a new row or changed the row id"
        entry = await service.get_full_entry(capture_id)
        assert entry is not None
        body = entry.get("request_body") or ""
        assert "user=admin&role=admin" in body, f"history kept the original request body: {body!r}"
        assert "user=alice" not in body, f"the original body leaked into history: {body!r}"
        assert entry.get("status_code") == 200
        assert app._exception is None
        await service.close()


async def test_unedited_special_toggle_does_not_mark_modified(monkeypatch, tmp_path) -> None:
    """No edit + Special ON/OFF then Forward: was_modified stays False, no update_request call."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("sealed-special-unedited", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1
        capture_id = history[0]["id"]

        update_calls: list[tuple] = []
        original_update = getattr(service, "update_request", None)
        if original_update is not None:

            async def spy_update(*args, **kwargs):
                update_calls.append((args, kwargs))
                return await original_update(*args, **kwargs)

            monkeypatch.setattr(service, "update_request", spy_update)

        await pilot.click(_header_button(app, "special"))
        await _settle(pilot, 30)
        await pilot.click(_header_button(app, "special"))
        await _settle(pilot, 30)

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded and forwarded[0][0] == req.id, "Forward did not reach the proxy"
        assert forwarded[0][1] is None, (
            f"an unedited request with Special toggled sent a modified raw: {forwarded[0][1]!r}"
        )
        assert req.was_modified is False, "Special ON/OFF without edits must not mark the request modified"
        assert screen._intercept_req is None

        req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        req.set_state("forwarded")
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)

        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected one completed row, got {history}"
        assert history[0]["id"] == capture_id
        entry = await service.get_full_entry(capture_id)
        assert entry is not None and entry.get("status_code") == 200
        assert "user=alice" in (entry.get("request_body") or "")
        assert update_calls == [], f"update_request was called after an unedited Special toggle: {update_calls}"
        assert app._exception is None
        await service.close()


async def test_drop_deletes_the_history_row(monkeypatch, tmp_path) -> None:
    """S3: Drop removes the capture-time history row of the dropped request."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("sealed-drop", "GET", "http://target.test/dropped", body="")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1, f"captured request not stored: {history}"
        capture_id = history[0]["id"]

        await pilot.click(_header_button(app, "drop"))
        await _settle(pilot, 120, until=lambda: bool(dropped))
        assert dropped == [req.id], "Drop did not reach the proxy"
        assert forwarded == [], "Drop must not forward the request"
        assert screen._intercept_req is None, "the dropped request stayed in the Intercept tab"
        hint = app.query_one("#intercept-hint", Label)
        assert "Dropped" in str(hint.render()), f"hint does not say dropped: {hint.render()!r}"

        remaining = await _wait_history(service, pilot, lambda rows: not rows, frames=200)
        dropped_rows = [r for r in remaining if str(r.get("url", "")).endswith("/dropped")]
        assert dropped_rows == [], f"the dropped request stayed in history: {dropped_rows}"
        assert await service.count_history() == 0, "a dropped request left a row in HTTP storage"
        assert await service.get_full_entry(capture_id) is None
        assert app._exception is None
        await service.close()


async def test_drop_keeps_other_rows(monkeypatch, tmp_path) -> None:
    """Dropping one request leaves the other history row intact (same id, same fields)."""
    reset_event_bus()
    app = PentoolApp()
    req1 = _new_request("sealed-keep-1", "GET", "http://target.test/first", body="")
    req2 = _new_request("sealed-keep-2", "GET", "http://target.test/second", body="")
    server = ProxyServer()
    server._add_request(req1)
    server._add_request(req2)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req1)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1
        first_id = history[0]["id"]

        await _emit_capture(app, pilot, req2)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 2)
        assert len(history) == 2, f"expected two capture rows, got {history}"
        assert screen._intercept_req is req1, "the first request must stay active while the second is queued"

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 150, until=lambda: screen._intercept_req is req2)
        assert screen._intercept_req is req2, "the queued request did not become active after Forward"
        assert forwarded and forwarded[0][0] == req1.id

        await pilot.click(_header_button(app, "drop"))
        await _settle(pilot, 120, until=lambda: bool(dropped))
        assert dropped == [req2.id], "Drop did not target the active (second) request"

        remaining = await _wait_history(service, pilot, lambda rows: len(rows) == 1, frames=200)
        assert len(remaining) == 1, f"expected only the first row to remain, got {remaining}"
        assert remaining[0]["id"] == first_id, "dropping the second request changed the first row id"
        assert str(remaining[0].get("url", "")).endswith("/first")
        assert await service.count_history() == 1
        entry1 = await service.get_full_entry(first_id)
        assert entry1 is not None
        assert entry1.get("method") == "GET"
        assert str(entry1.get("url", "")).endswith("/first")
        assert app._exception is None
        await service.close()


async def test_drop_during_in_flight_store_leaves_no_row(monkeypatch, tmp_path) -> None:
    """Drop while the capture INSERT is still in flight still ends with no row."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("sealed-race", "GET", "http://target.test/in-flight", body="")
    server = ProxyServer()
    server._add_request(req)
    original_add = HttpStorage.add_request

    async def slow_add(self, *args, **kwargs):
        await asyncio.sleep(0.6)
        return await original_add(self, *args, **kwargs)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        monkeypatch.setattr(HttpStorage, "add_request", slow_add)

        await _emit_capture(app, pilot, req)
        await _settle(pilot, 200, until=lambda: screen._intercept_req is req)
        assert screen._intercept_req is req
        assert screen._pending_req_ids.get(req.id) == -1, "the capture INSERT resolved before Drop; race not exercised"

        await pilot.click(_header_button(app, "drop"))
        await _settle(pilot, 120, until=lambda: bool(dropped))
        assert dropped == [req.id], "Drop did not reach the proxy"
        assert forwarded == []
        assert screen._intercept_req is None

        await asyncio.sleep(1.0)
        await _settle(pilot, 60)

        history = await service.get_history(limit=20)
        assert history == [], f"the dropped request left a row after the in-flight store: {history}"
        assert await service.count_history() == 0
        assert req.id not in screen._pending_req_ids, "the pending row id entry survived the drop"
        assert app._exception is None
        await service.close()


# ── S6: last-tab guard (Pilot) ────────────────────────────────────────────────


async def test_last_tab_close_notifies_repeater(monkeypatch) -> None:
    """Closing the last Repeater tab keeps it open/active and notifies via notify_user."""
    app = PentoolApp()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await pilot.pause()
        screen = await _open_repeater(pilot)
        panel = screen._tabs_panel
        assert panel.tab_count == 1
        active_before = panel.active_tab_id
        notes = _spy_notify_user(screen, monkeypatch)

        await pilot.click(_header_button(app, "close_tab"))
        await _settle(pilot, 100, until=lambda: bool(notes))

        assert panel.tab_count == 1, "the last Repeater tab was closed"
        assert panel.active_tab_id == active_before, "the active tab changed after a refused close"
        assert any(msg == LAST_TAB_MESSAGE and kw.get("severity") == "warning" for msg, kw in notes), (
            f"expected notify_user({LAST_TAB_MESSAGE!r}, severity='warning'), got {notes}"
        )
        await pilot.pause(0.2)
        warning_texts = _warning_toast_texts(app)
        assert warning_texts, "no -warning Toast was mounted for the refused last-tab close"
        assert any(LAST_TAB_MESSAGE in text for text in warning_texts), (
            f"the warning toast does not carry the message text: {warning_texts}"
        )
        assert app._exception is None


async def test_last_tab_close_notifies_intruder(monkeypatch) -> None:
    """Closing the last Intruder tab keeps it open/active and notifies via notify_user."""
    app = PentoolApp()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await pilot.pause()
        screen = await _open_intruder(pilot)
        panel = screen._tc_panel
        assert panel.tab_count == 1
        active_before = panel.active_tab_id
        notes = _spy_notify_user(screen, monkeypatch)

        screen.action_close_tab()
        await _settle(pilot, 100, until=lambda: bool(notes))

        assert panel.tab_count == 1, "the last Intruder tab was closed"
        assert panel.active_tab_id == active_before, "the active tab changed after a refused close"
        assert any(msg == LAST_TAB_MESSAGE and kw.get("severity") == "warning" for msg, kw in notes), (
            f"expected notify_user({LAST_TAB_MESSAGE!r}, severity='warning'), got {notes}"
        )
        await pilot.pause(0.2)
        warning_texts = _warning_toast_texts(app)
        assert warning_texts, "no -warning Toast was mounted for the refused last-tab close"
        assert any(LAST_TAB_MESSAGE in text for text in warning_texts), (
            f"the warning toast does not carry the message text: {warning_texts}"
        )
        assert app._exception is None


async def test_second_close_still_closes_and_is_silent(monkeypatch) -> None:
    """With two tabs, closing one works and emits no last-tab warning."""
    app = PentoolApp()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await pilot.pause()
        screen = await _open_repeater(pilot)
        panel = screen._tabs_panel
        first_id = panel.active_tab_id
        assert panel.tab_count == 1 and first_id

        await pilot.click(_header_button(app, "new_tab"))
        await _settle(
            pilot,
            150,
            until=lambda: panel.tab_count == 2 and panel.active_tab_id not in (None, first_id),
        )
        assert panel.tab_count == 2, "the new tab was not created"
        second_id = panel.active_tab_id
        assert second_id and second_id != first_id

        notes = _spy_notify_user(screen, monkeypatch)
        await pilot.click(_header_button(app, "close_tab"))
        await _settle(pilot, 150, until=lambda: panel.tab_count == 1)

        assert panel.tab_count == 1, "closing the second tab did not leave one tab"
        assert panel.active_tab_id == first_id, "the neighbour tab did not become active"
        assert not any(msg == LAST_TAB_MESSAGE for msg, _kw in notes), (
            f"closing a closable tab emitted the last-tab warning: {notes}"
        )
        await pilot.pause(0.2)
        warning_texts = _warning_toast_texts(app)
        assert not any(LAST_TAB_MESSAGE in text for text in warning_texts), (
            f"unexpected last-tab warning toast: {warning_texts}"
        )
        assert app._exception is None


async def test_panel_can_close_tab_contract() -> None:
    """TabbedContentPanel exposes min_tabs/can_close_tab and keeps its silent min_tabs no-op."""
    closed: list[str] = []

    class _PanelApp(App):
        def compose(self) -> ComposeResult:
            yield TabbedContentPanel(id="sealed-tabs", tab_id_prefix="sealed-tab-", min_tabs=1)

        def on_mount(self) -> None:
            panel = self.query_one("#sealed-tabs", TabbedContentPanel)
            panel.set_default_state_factory(lambda tid, name: _PanelTabState(tab_id=tid, name=name))

        @on(TabbedContentPanel.TabClosed)
        def _tab_closed(self, event: TabbedContentPanel.TabClosed) -> None:
            closed.append(event.tab_id)

    app = _PanelApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        panel = app.query_one("#sealed-tabs", TabbedContentPanel)
        assert panel.min_tabs == 1
        assert panel.tab_count == 0
        assert panel.can_close_tab is False

        panel.action_new_tab(name="A")
        await pilot.pause()
        assert panel.tab_count == 1
        assert panel.min_tabs == 1
        assert panel.can_close_tab is False, "can_close_tab must be False at tab_count == min_tabs"

        panel.action_close_tab()
        await _settle(pilot, 40)
        assert panel.tab_count == 1, "panel.action_close_tab() closed the last tab at min_tabs"
        assert closed == [], "a refused panel close must not post TabClosed"

        panel._min_tabs = 0
        assert panel.min_tabs == 0
        assert panel.can_close_tab is True
        panel._min_tabs = 1

        panel.action_new_tab(name="B")
        await pilot.pause()
        assert panel.tab_count == 2
        assert panel.can_close_tab is True, "can_close_tab must be True above min_tabs"

        panel.action_close_tab()
        await _settle(pilot, 80, until=lambda: len(closed) == 1 and panel.tab_count == 1)
        assert panel.tab_count == 1
        assert len(closed) == 1, "closing a closable tab did not post TabClosed"
        assert app._exception is None


async def test_scanner_close_guard_uses_notify_user(monkeypatch) -> None:
    """PRO Scanner last-tab guard notifies through screen.notify_user (skipped without PRO)."""
    pro_scanner = REPO_ROOT / "pro" / "pentool" / "tui" / "screens" / "scanner" / "screen.py"
    if not pro_scanner.is_file():
        pytest.skip("PRO scanner tree is not present")
    try:
        from pentool.tui.screens.scanner.screen import ScannerScreen

        import pentool.core.license as license_module
    except ModuleNotFoundError:
        pytest.skip("PRO scanner tree is not importable")

    from pentool.core.license import LicenseInfo

    pro = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])
    monkeypatch.setattr(license_module, "get_session_license", lambda: pro)
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45), notifications=True) as pilot:
        await pilot.pause()
        pilot.app.action_switch_module("scanner")
        screen = None
        for _ in range(200):
            await pilot.pause()
            candidate = pilot.app.module_screen("scanner")
            if candidate is not None and getattr(candidate, "_active_tab_id", None) is not None:
                screen = candidate
                break
        assert isinstance(screen, ScannerScreen), "ScannerScreen did not mount with an active tab"
        active_before = screen._active_tab_id
        notes = _spy_notify_user(screen, monkeypatch)

        screen.action_close_tab()
        await _settle(pilot, 100, until=lambda: bool(notes))

        assert any(msg == LAST_TAB_MESSAGE and kw.get("severity") == "warning" for msg, kw in notes), (
            f"Scanner must notify through screen.notify_user; got {notes}"
        )
        assert screen._active_tab_id == active_before, "the last Scanner tab changed after a refused close"
        assert app._exception is None


# ══════════════════════════════════════════════════════════════════════════════
# DEFECT-INTERCEPT-2 addendum — D1: daemon IPC modified flag (SPEC §12.3/§12.4)
# ══════════════════════════════════════════════════════════════════════════════

D1_REQUIRED_TO_DICT_KEYS = {
    "id",
    "method",
    "url",
    "headers",
    "body",
    "timestamp",
    "state",
    "is_https",
    "is_websocket",
    "response",
}


def test_to_dict_carries_was_modified() -> None:
    """to_dict() emits was_modified: False fresh, True after forward(id, raw)."""
    req = _new_request("d1-dict", "POST", "http://target.test/login", body="user=alice")
    fresh = req.to_dict()
    assert "was_modified" in fresh, f"to_dict() does not carry was_modified: {sorted(fresh)}"
    assert fresh["was_modified"] is False, "a fresh request must serialize was_modified False"
    assert D1_REQUIRED_TO_DICT_KEYS <= set(fresh), (
        f"to_dict() lost required keys: {sorted(D1_REQUIRED_TO_DICT_KEYS - set(fresh))}"
    )

    server = ProxyServer()
    server._add_request(req)
    server.forward(
        "d1-dict",
        modified_raw="POST /login HTTP/1.1\r\nHost: target.test\r\n\r\nuser=admin&role=admin",
    )
    edited = req.to_dict()
    assert edited["was_modified"] is True, "a forwarded edited request must serialize was_modified True"
    assert D1_REQUIRED_TO_DICT_KEYS <= set(edited), (
        f"to_dict() lost required keys after Forward: {sorted(D1_REQUIRED_TO_DICT_KEYS - set(edited))}"
    )


def test_from_dict_restores_was_modified() -> None:
    """from_dict() restores was_modified: True when truthy, False when missing/falsy."""
    edited_payload = {
        "id": "d1-from",
        "method": "POST",
        "url": "http://target.test/login?next=/admin",
        "headers": {"Host": "target.test", "X-Edited": "1"},
        "body": "user=admin&role=admin",
        "timestamp": "",
        "state": "forwarded",
        "was_modified": True,
    }
    restored = InterceptedRequest.from_dict(edited_payload)
    assert restored.was_modified is True, "from_dict() did not restore was_modified True"
    assert restored.body == "user=admin&role=admin"
    assert restored.method == "POST"
    assert restored.url == "http://target.test/login?next=/admin"
    assert restored.headers.get("X-Edited") == "1"
    assert restored._modified_raw == "", "a reconstructed edited request must use the falsy '' marker"

    without_key = {key: value for key, value in edited_payload.items() if key != "was_modified"}
    legacy = InterceptedRequest.from_dict(without_key)
    assert legacy.was_modified is False, "a payload without was_modified (old daemon) must yield False"
    assert legacy._modified_raw is None

    truthy = dict(edited_payload, was_modified="yes")
    truthy_restored = InterceptedRequest.from_dict(truthy)
    assert truthy_restored.was_modified is True, "a truthy non-bool was_modified must yield True"
    assert truthy_restored._modified_raw == "", "the truthy marker must stay falsy for the engine"


def test_from_dict_of_daemon_payload_round_trips() -> None:
    """from_dict(to_dict(req)) preserves was_modified and the edited request fields."""
    req = _new_request("d1-roundtrip", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)
    edited_raw = "POST /login HTTP/1.1\r\nHost: target.test\r\n\r\nuser=admin&role=admin"
    server.forward("d1-roundtrip", modified_raw=edited_raw)
    parsed = parse_http_request(edited_raw)
    req.method = parsed.method
    req.url = parsed.url
    req.headers = dict(parsed.headers)
    req.body = parsed.body

    restored = InterceptedRequest.from_dict(req.to_dict())
    assert restored.was_modified is True, "the round-trip lost the was_modified flag"
    assert restored.method == parsed.method
    assert restored.url == parsed.url
    assert restored.body == parsed.body == "user=admin&role=admin"
    parsed_restored = restored.to_parsed_request()
    assert parsed_restored.method == parsed.method
    assert parsed_restored.url == parsed.url
    assert parsed_restored.body == "user=admin&role=admin"


def test_daemon_completed_payload_carries_was_modified(monkeypatch) -> None:
    """The daemon's completed payload carries was_modified True and the edited body."""
    reset_event_bus()
    daemon = ProxyDaemon.__new__(ProxyDaemon)
    sent: list[tuple[str, dict]] = []

    def collect(name, data):
        sent.append((name, data))

    monkeypatch.setattr(daemon, "send_event", collect)
    daemon._subscribe_proxy_events()

    req = _new_request("d1-payload", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)
    edited_raw = "POST /login HTTP/1.1\r\nHost: target.test\r\n\r\nuser=admin&role=admin"
    server.forward("d1-payload", modified_raw=edited_raw)
    parsed = parse_http_request(edited_raw)
    req.method = parsed.method
    req.url = parsed.url
    req.headers = dict(parsed.headers)
    req.body = parsed.body
    req.set_state("forwarded")

    get_event_bus().emit(ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req))
    completed = [(name, data) for name, data in sent if name == "completed"]
    assert len(completed) == 1, f"the daemon did not send a completed event: {sent}"
    data = completed[0][1]
    assert data["request_id"] == req.id
    assert data["status_code"] == 200
    request_payload = data["request"]
    assert request_payload["was_modified"] is True, (
        f"the daemon completed payload lost was_modified: {sorted(request_payload)}"
    )
    assert request_payload["body"] == "user=admin&role=admin"


def test_client_handle_event_preserves_was_modified() -> None:
    """ProxyClient._handle_event re-emits was_modified True and tolerates a missing key."""
    reset_event_bus()
    received: list[ProxyRequestCompleted] = []
    get_event_bus().subscribe(ProxyRequestCompleted, received.append)
    client = ProxyClient.__new__(ProxyClient)
    request_payload = {
        "id": "r1",
        "method": "POST",
        "url": "http://target.test/login",
        "headers": {"Host": "target.test"},
        "body": "user=admin&role=admin",
        "timestamp": "",
        "state": "forwarded",
        "is_https": False,
        "is_websocket": False,
        "response": None,
        "was_modified": True,
    }
    client._handle_event(
        {
            "kind": "event",
            "name": "completed",
            "data": {"request_id": "r1", "status_code": 200, "request": request_payload},
        }
    )
    assert len(received) == 1, f"the client did not re-emit ProxyRequestCompleted: {received}"
    event = received[0]
    assert event.request is not None
    assert event.request.was_modified is True, "the client re-emit lost the was_modified flag"
    assert event.request.body == "user=admin&role=admin"
    assert event.request_id == "r1"
    assert event.status_code == 200

    received.clear()
    legacy_payload = {key: value for key, value in request_payload.items() if key != "was_modified"}
    client._handle_event(
        {
            "kind": "event",
            "name": "completed",
            "data": {"request_id": "r2", "status_code": 204, "request": legacy_payload},
        }
    )
    assert len(received) == 1, "the client dropped a legacy completed event without was_modified"
    legacy_event = received[0]
    assert legacy_event.request is not None
    assert legacy_event.request.was_modified is False, "a payload without was_modified must yield was_modified False"
    assert legacy_event.request_id == "r2"
    assert legacy_event.status_code == 204


async def test_daemon_shaped_completed_event_updates_history(monkeypatch, tmp_path) -> None:
    """D1 Pilot: a daemon-shaped completed object (new instance) updates the history row."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("d1-daemon-shape", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1, f"captured request not stored: {history}"
        capture_id = history[0]["id"]

        panel = app.query_one("#intercept-panel", ContentPanel)
        editor = panel.content_widget
        original_text = editor.text
        assert "user=alice" in original_text, f"intercepted request not shown in editor: {original_text!r}"
        editor.load_text(original_text.replace("user=alice", "user=admin&role=admin"))
        await pilot.pause()
        assert "user=admin&role=admin" in editor.text

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded, "Forward did not reach the proxy"
        _forwarded_id, forwarded_raw = forwarded[0]
        assert forwarded_raw is not None and "user=admin&role=admin" in forwarded_raw
        parsed = parse_http_request(forwarded_raw)

        # A different object built through from_dict, exactly like the daemon client delivers it.
        completed_req = InterceptedRequest.from_dict(
            {
                "id": req.id,
                "method": parsed.method,
                "url": parsed.url,
                "headers": dict(parsed.headers),
                "body": parsed.body,
                "timestamp": req.timestamp.isoformat(),
                "state": "forwarded",
                "is_https": False,
                "is_websocket": False,
                "response": None,
                "was_modified": True,
            }
        )
        assert completed_req is not req, "the daemon-shaped completed request must be a new object"
        completed_req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=completed_req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)
        assert not done.is_alive()

        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected exactly one history row, got {history}"
        assert history[0]["id"] == capture_id, "the daemon-shaped completion changed the row id"
        entry = await service.get_full_entry(capture_id)
        assert entry is not None
        body = entry.get("request_body") or ""
        assert "user=admin&role=admin" in body, f"the daemon-shaped event did not update the body: {body!r}"
        assert "user=alice" not in body, f"the original body survived the daemon-shaped event: {body!r}"
        assert entry.get("status_code") == 200
        assert entry.get("edited") == 1, "update_request must set edited = 1 on the history row"
        assert app._exception is None
        await service.close()


async def test_daemon_shaped_unedited_forward_skips_update_request(monkeypatch, tmp_path) -> None:
    """D1 Pilot: an unedited daemon-shaped completion must not call update_request."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("d1-daemon-unedited", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1
        capture_id = history[0]["id"]

        update_calls: list[tuple] = []
        original_update = getattr(service, "update_request", None)
        if original_update is not None:

            async def spy_update(*args, **kwargs):
                update_calls.append((args, kwargs))
                return await original_update(*args, **kwargs)

            monkeypatch.setattr(service, "update_request", spy_update)

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded and forwarded[0][0] == req.id, "Forward did not reach the proxy"
        assert screen._intercept_req is None

        completed_req = InterceptedRequest.from_dict(
            {
                "id": req.id,
                "method": req.method,
                "url": req.url,
                "headers": dict(req.headers),
                "body": req.body,
                "timestamp": req.timestamp.isoformat(),
                "state": "forwarded",
                "is_https": False,
                "is_websocket": False,
                "response": None,
                "was_modified": False,
            }
        )
        completed_req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=completed_req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)

        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected one completed row, got {history}"
        assert history[0]["id"] == capture_id
        entry = await service.get_full_entry(capture_id)
        assert entry is not None and entry.get("status_code") == 200
        assert "user=alice" in (entry.get("request_body") or ""), "the unedited request body must stay"
        assert entry.get("edited") == 0, "an unedited forward must keep edited = 0"
        assert update_calls == [], f"update_request was called for an unedited daemon-shaped forward: {update_calls}"
        assert app._exception is None
        await service.close()


async def test_update_request_sets_edited_column(http_storage: HttpStorage) -> None:
    """HttpStorage.update_request sets edited = 1 on the updated row only."""
    first_id = await http_storage.add_request(_parsed("POST", "http://target.test/login", body="user=alice"))
    second_id = await http_storage.add_request(_parsed("GET", "http://target.test/other"))
    rows_before = {row["id"]: row for row in await http_storage.get_metadata_batch()}
    assert rows_before[first_id]["edited"] == 0, "add_request must write edited = 0"
    assert rows_before[second_id]["edited"] == 0

    await http_storage.update_request(
        first_id, _parsed("POST", "http://target.test/login", body="user=admin&role=admin")
    )
    rows_after = {row["id"]: row for row in await http_storage.get_metadata_batch()}
    assert rows_after[first_id]["edited"] == 1, "update_request must set edited = 1 on the updated row"
    assert rows_after[second_id]["edited"] == 0, "update_request must not touch another row"


# ══════════════════════════════════════════════════════════════════════════════
# DEFECT-INTERCEPT-2 addendum — D2: late-mounted intercept editor (SPEC §12.6/§12.7)
# ══════════════════════════════════════════════════════════════════════════════

PLACEHOLDER_TEXT = "(No requests waiting for intercept)"


async def _open_proxy_history(pilot):
    """Open Proxy via the hotkey and stay on the default HTTP History tab."""
    from pentool.tui.screens.proxy.screen import ProxyScreen

    pilot.app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("P")
    screen = None
    for _ in range(120):
        await pilot.pause()
        hits = pilot.app.query(ProxyScreen)
        if hits:
            screen = hits.first()
            break
    assert screen is not None, "ProxyScreen did not mount after the P hotkey"
    return screen


async def _setup_intercept_late_mount(app, pilot, monkeypatch, tmp_path, server: ProxyServer):
    """Like _setup_intercept, but never click the Intercept chip before the first capture."""
    screen = await _open_proxy_history(pilot)
    assert not app.query("#intercept-panel"), "the Intercept tab body must not be mounted before the capture"
    proxy = app._proxy
    assert proxy is not None, "the app did not construct a proxy facade"
    monkeypatch.setattr(type(proxy), "is_running", property(lambda _self: True))
    forwarded: list[tuple[str, str | None]] = []
    dropped: list[str] = []

    def fake_forward(request_id, modified=None):
        forwarded.append((request_id, modified))
        server.forward(request_id, modified_raw=modified)

    monkeypatch.setattr(proxy, "forward", fake_forward)
    monkeypatch.setattr(proxy, "drop", lambda request_id: dropped.append(request_id))

    await pilot.click(_header_button(app, "intercept"))
    await _settle(pilot, 30, until=lambda: bool(app._proxy.intercept_enabled))
    assert app._proxy.intercept_enabled is True, "the header toggle did not enable Intercept"

    service = app._proxy_service
    await service._storage.init_db(str(tmp_path / "proxy.db"))
    service._storage_ready = True
    return screen, service, forwarded, dropped


def _intercept_editor_text(app) -> str | None:
    """Text of the Intercept editor, or None while the lazy Intercept body is not mounted."""
    if not app.query("#intercept-panel"):
        return None
    try:
        panel = app.query_one("#intercept-panel", ContentPanel)
        return panel.content_widget.text
    except Exception:  # noqa: BLE001 - the pane body may still be composing
        return None


def _sent_request_text(app) -> str:
    widgets = list(app.query("#intercept-sent-req"))
    if not widgets:
        return ""
    return str(widgets[0].get_text())


def _has_visible_header_action(app, action: str) -> bool:
    return any(
        getattr(button, "data_action", "") == action and button.display for button in app.query(".hdr-state, .hdr-act")
    )


async def test_intercept_editor_resets_when_body_unmounts(monkeypatch, tmp_path) -> None:
    """D2: switching away and back with a waiting request repaints the editor and resets sync."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("d2-remount", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)
        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1, f"captured request not stored: {history}"
        capture_id = history[0]["id"]

        await _settle(pilot, 200, until=lambda: "POST /login HTTP/1.1" in (_intercept_editor_text(app) or ""))
        text = _intercept_editor_text(app) or ""
        assert "POST /login HTTP/1.1" in text, f"the intercept editor was not painted before switching: {text!r}"
        assert PLACEHOLDER_TEXT not in text, "the intercept editor shows the placeholder before switching"
        assert screen._intercept_editor_synced is True, "the intercept editor is not synced before switching"

        subtabs = app.query_one("#proxy-subtabs")
        await pilot.click("#hdr-tab-2")
        await _settle(pilot, 200, until=lambda: subtabs.active == "tab-http-history")
        assert subtabs.active == "tab-http-history", "the HTTP History chip did not activate"
        await _settle(pilot, 30)

        await pilot.click("#hdr-tab-3")
        await _settle(
            pilot, 200, until=lambda: subtabs.active == "tab-ws-history" and not app.query("#intercept-panel")
        )
        assert subtabs.active == "tab-ws-history", "the WS History chip did not activate"
        assert not app.query("#intercept-panel"), "the Intercept body was not unmounted after WS History"

        await pilot.click("#hdr-tab-1")
        await _settle(
            pilot,
            200,
            until=lambda: subtabs.active == "tab-intercept" and _intercept_editor_text(app) is not None,
        )
        assert subtabs.active == "tab-intercept", "the Intercept chip did not activate"
        await _settle(
            pilot,
            300,
            until=lambda: "POST /login HTTP/1.1" in (_intercept_editor_text(app) or ""),
        )
        text = _intercept_editor_text(app) or ""
        assert "POST /login HTTP/1.1" in text, (
            f"the remounted Intercept editor shows the placeholder instead of the waiting request: {text!r}"
        )
        assert "Host:" in text, f"the remounted editor lost the headers: {text!r}"
        assert "user=alice" in text, f"the remounted editor lost the body: {text!r}"
        assert PLACEHOLDER_TEXT not in text, "the remounted editor shows the placeholder"
        assert screen._intercept_editor_synced is True, "the sync flag is inconsistent after the remount"

        update_calls: list[tuple] = []
        original_update = getattr(service, "update_request", None)
        if original_update is not None:

            async def spy_update(*args, **kwargs):
                update_calls.append((args, kwargs))
                return await original_update(*args, **kwargs)

            monkeypatch.setattr(service, "update_request", spy_update)

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded, "Forward did not reach the proxy"
        forwarded_id, forwarded_modified = forwarded[0]
        assert forwarded_id == req.id
        assert forwarded_modified is None, (
            f"Forward without typing after the remount sent the placeholder as an edit: {forwarded_modified!r}"
        )
        assert req.was_modified is False, "an unedited Forward after the remount must not mark the request modified"
        sent_text = _sent_request_text(app)
        assert "POST /login HTTP/1.1" in sent_text, f"the Sent Request panel does not show the original: {sent_text!r}"
        assert PLACEHOLDER_TEXT not in sent_text, "the Sent Request panel shows the placeholder"

        req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        req.set_state("forwarded")
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)
        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected one completed row, got {history}"
        assert history[0]["id"] == capture_id
        entry = await service.get_full_entry(capture_id)
        assert entry is not None
        assert "user=alice" in (entry.get("request_body") or ""), "the original request body must be kept"
        assert entry.get("edited") == 0, "an unedited Forward must not mark the row edited"
        assert update_calls == [], f"update_request was called for an unedited remount Forward: {update_calls}"
        assert app._exception is None
        await service.close()


async def test_intercept_request_painted_when_body_mounts_late(monkeypatch, tmp_path) -> None:
    """D2: a request captured before the Intercept body mounts appears once it mounts."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("d2-late-paint", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, _forwarded, _dropped = await _setup_intercept_late_mount(
            app, pilot, monkeypatch, tmp_path, server
        )
        await _emit_capture(app, pilot, req)
        await _settle(pilot, 300, until=lambda: screen._intercept_req is req)
        assert screen._intercept_req is req, "the intercepted request is not waiting on the Proxy screen"
        await _settle(
            pilot,
            300,
            until=lambda: "POST /login HTTP/1.1" in (_intercept_editor_text(app) or ""),
        )
        text = _intercept_editor_text(app) or ""
        assert "POST /login HTTP/1.1" in text, f"the late-mounted Intercept editor does not show the request: {text!r}"
        assert "Host:" in text, f"the late-mounted editor lost the headers: {text!r}"
        assert "user=alice" in text, f"the late-mounted editor lost the body: {text!r}"
        assert PLACEHOLDER_TEXT not in text, "the editor still shows the placeholder after the mount"
        assert screen._intercept_editor_synced is True, "the Intercept editor is not marked synced after the mount"
        hint = str(app.query_one("#intercept-hint", Label).render())
        assert "Intercepted" in hint and "POST" in hint, f"the hint does not agree with the editor: {hint!r}"
        assert app._exception is None
        await service.close()


async def test_forward_without_typing_after_late_mount_forwards_original(monkeypatch, tmp_path) -> None:
    """D2: Forward without edits after a late mount sends modified None and keeps the original."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("d2-late-unedited", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept_late_mount(
            app, pilot, monkeypatch, tmp_path, server
        )
        await _emit_capture(app, pilot, req)
        await _settle(pilot, 300, until=lambda: screen._intercept_req is req)
        assert screen._intercept_req is req
        await _settle(pilot, 300, until=lambda: _intercept_editor_text(app) is not None)
        await _settle(pilot, 60)

        update_calls: list[tuple] = []
        original_update = getattr(service, "update_request", None)
        if original_update is not None:

            async def spy_update(*args, **kwargs):
                update_calls.append((args, kwargs))
                return await original_update(*args, **kwargs)

            monkeypatch.setattr(service, "update_request", spy_update)

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded, "Forward did not reach the proxy"
        forwarded_id, forwarded_modified = forwarded[0]
        assert forwarded_id == req.id
        assert forwarded_modified is None, (
            f"Forward without typing sent the unsynced editor text as an edit: {forwarded_modified!r}"
        )
        assert req.was_modified is False, "an unedited late-mount Forward must not mark the request modified"
        sent_text = _sent_request_text(app)
        assert "POST /login HTTP/1.1" in sent_text, (
            f"the Sent Request panel does not show the original request: {sent_text!r}"
        )
        assert PLACEHOLDER_TEXT not in sent_text, "the Sent Request panel shows the placeholder"

        req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        req.set_state("forwarded")
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)
        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected one completed row, got {history}"
        entry = await service.get_full_entry(history[0]["id"])
        assert entry is not None
        assert "user=alice" in (entry.get("request_body") or ""), "the original request body must be kept"
        assert "user=admin" not in (entry.get("request_body") or "")
        assert update_calls == [], f"update_request was called for an unedited late-mount forward: {update_calls}"
        assert app._exception is None
        await service.close()


@pytest.mark.parametrize(
    "stale_text",
    [
        PLACEHOLDER_TEXT,
        "GET /previous-request HTTP/1.1\r\nHost: old.test\r\n\r\nprevious-body",
    ],
)
async def test_placeholder_or_previous_text_is_never_sent_as_edit(monkeypatch, tmp_path, stale_text) -> None:
    """D2: an unsynced editor holding placeholder or previous text is never forwarded as an edit."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("d2-stale", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept(app, pilot, monkeypatch, tmp_path, server)
        await _capture_active(app, pilot, screen, req)

        panel = app.query_one("#intercept-panel", ContentPanel)
        editor = panel.content_widget
        editor.load_text(stale_text)
        await pilot.pause()
        screen._intercept_editor_synced = False

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded, "Forward did not reach the proxy"
        forwarded_id, forwarded_modified = forwarded[0]
        assert forwarded_id == req.id
        assert forwarded_modified is None, f"Forward sent the unsynced editor text as an edit: {forwarded_modified!r}"
        assert req.was_modified is False, "an unsynced editor must not mark the request modified"
        assert stale_text not in _sent_request_text(app), "the Sent Request panel shows the stale editor text"
        assert app._exception is None
        await service.close()


async def test_special_toggle_before_mount_does_not_eat_the_request(monkeypatch, tmp_path) -> None:
    """D2: toggling Special while the editor is unsynced must not replace the request."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("d2-special-late", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, _forwarded, _dropped = await _setup_intercept_late_mount(
            app, pilot, monkeypatch, tmp_path, server
        )
        await _emit_capture(app, pilot, req)
        await _settle(pilot, 300, until=lambda: screen._intercept_req is req)
        assert screen._intercept_req is req
        await _settle(pilot, 300, until=lambda: _intercept_editor_text(app) is not None)
        await _settle(pilot, 300, until=lambda: _has_visible_header_action(app, "special"))
        await _settle(pilot, 30)

        await pilot.click(_header_button(app, "special"))
        await _settle(pilot, 60)
        text = _intercept_editor_text(app) or ""
        assert "POST /login HTTP/1.1" in text, f"the Special toggle lost the waiting request in the editor: {text!r}"
        assert "user=alice" in text, f"the editor lost the body after the Special toggle: {text!r}"
        assert PLACEHOLDER_TEXT not in text, "the editor shows the placeholder after the Special toggle"
        raw_full = getattr(screen, "_intercept_raw_full", "")
        assert "POST /login HTTP/1.1" in raw_full, (
            f"_intercept_raw_full was overwritten by the Special toggle: {raw_full!r}"
        )
        assert PLACEHOLDER_TEXT not in raw_full, "_intercept_raw_full holds the placeholder"
        assert app._exception is None
        await service.close()


async def test_late_mount_then_edit_still_updates_history(monkeypatch, tmp_path) -> None:
    """D2: editing after a late mount still forwards the edited request and updates history."""
    reset_event_bus()
    app = PentoolApp()
    req = _new_request("d2-late-edit", "POST", "http://target.test/login", body="user=alice")
    server = ProxyServer()
    server._add_request(req)

    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause()
        screen, service, forwarded, _dropped = await _setup_intercept_late_mount(
            app, pilot, monkeypatch, tmp_path, server
        )
        await _emit_capture(app, pilot, req)
        await _settle(pilot, 300, until=lambda: screen._intercept_req is req)
        assert screen._intercept_req is req
        await _settle(
            pilot,
            300,
            until=lambda: "POST /login HTTP/1.1" in (_intercept_editor_text(app) or ""),
        )
        text = _intercept_editor_text(app) or ""
        assert "user=alice" in text, f"the late-mounted editor does not show the request body: {text!r}"
        assert PLACEHOLDER_TEXT not in text, "the late-mounted editor shows the placeholder"

        history = await _wait_history(service, pilot, lambda rows: len(rows) >= 1)
        assert len(history) == 1, f"captured request not stored: {history}"
        capture_id = history[0]["id"]

        panel = app.query_one("#intercept-panel", ContentPanel)
        editor = panel.content_widget
        editor.load_text(editor.text.replace("user=alice", "user=admin&role=admin"))
        await pilot.pause()
        assert "user=admin&role=admin" in editor.text

        await pilot.click(_header_button(app, "forward"))
        await _settle(pilot, 120, until=lambda: bool(forwarded))
        assert forwarded, "Forward did not reach the proxy"
        forwarded_id, forwarded_raw = forwarded[0]
        assert forwarded_id == req.id
        assert forwarded_raw is not None, "Forward sent no modified request text"
        assert "user=admin&role=admin" in forwarded_raw, (
            f"the forwarded request lost the edited body: {forwarded_raw!r}"
        )
        assert "user=alice" not in forwarded_raw, (
            f"the original body leaked into the forwarded request: {forwarded_raw!r}"
        )

        parsed = parse_http_request(forwarded_raw)
        req.method = parsed.method
        req.url = parsed.url
        req.headers = dict(parsed.headers)
        req.body = parsed.body
        req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
        req.set_state("forwarded")
        done = _emit_from_proxy_thread(
            ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
        )
        await _settle(pilot, 200, until=lambda: not done.is_alive())
        done.join(timeout=2)
        assert not done.is_alive()

        history = await _wait_history(service, pilot, lambda rows: bool(rows) and rows[0].get("status_code") == 200)
        assert len(history) == 1, f"expected exactly one history row, got {history}"
        assert history[0]["id"] == capture_id
        entry = await service.get_full_entry(capture_id)
        assert entry is not None
        body = entry.get("request_body") or ""
        assert "user=admin&role=admin" in body, f"history kept the original request body: {body!r}"
        assert "user=alice" not in body, f"the original body leaked into history: {body!r}"
        assert entry.get("status_code") == 200
        assert app._exception is None
        await service.close()
