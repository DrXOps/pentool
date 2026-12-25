"""E2E scenarios S2/S3: Intercept — edit the body and forward, or drop.

The real proxy process is not started. The test injects `ProxyRequestCaptured`
on the EventBus from a worker thread (exactly how the proxy thread delivers it),
edits the request in the Intercept tab's editor, clicks the header Forward/Drop
action and checks what reached the proxy boundary and HTTP storage.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

import pytest
from textual.widgets import Label

from pentool.api.proxy_api import InterceptedRequest
from pentool.core.event_bus import get_event_bus, reset_event_bus
from pentool.core.events import ProxyRequestCaptured, ProxyRequestCompleted
from pentool.tui.app import PentoolApp
from pentool.tui.widgets.content_panel import ContentPanel
from pentool.utils.parser import ParsedResponse, parse_http_request


def _emit_from_proxy_thread(event) -> threading.Thread:
    """Emit an EventBus event from a separate thread, like the proxy worker."""
    thread = threading.Thread(target=get_event_bus().emit, args=(event,), daemon=True)
    thread.start()
    return thread


async def _settle(pilot, frames: int = 40, until=None) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause()


def _header_button(app, action: str):
    for button in app.query(".hdr-state, .hdr-act"):
        if getattr(button, "data_action", "") == action and button.display:
            return button
    raise AssertionError(f"no visible header button for action {action!r}")


def _new_request(req_id: str, method: str, url: str, body: str = "") -> InterceptedRequest:
    return InterceptedRequest(
        id=req_id,
        method=method,
        url=url,
        headers={"Host": "target.test", "Content-Type": "application/x-www-form-urlencoded"},
        body=body,
        timestamp=datetime.now(timezone.utc),
    )


async def _open_intercept_tab(pilot):
    """Open Proxy via the hotkey and show the Intercept sub-tab."""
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
    await pilot.click("#hdr-tab-1")  # the Intercept chip
    await _settle(pilot, 200, until=lambda: bool(pilot.app.query("#intercept-panel")))
    assert pilot.app.query("#intercept-panel"), "the Intercept tab body did not mount"
    return screen


async def _intercept_a_request(app, pilot, monkeypatch, tmp_path, req):
    """Enable Intercept via the header toggle, inject *req* on the EventBus and wait until shown."""
    screen = await _open_intercept_tab(pilot)

    proxy = app._proxy
    assert proxy is not None, "the app did not construct a proxy facade"
    monkeypatch.setattr(type(proxy), "is_running", property(lambda _self: True))
    forwarded: list[tuple[str, str | None]] = []
    dropped: list[str] = []

    def _fake_forward(request_id, modified=None):
        forwarded.append((request_id, modified))
        if modified is not None:
            # Mirror ProxyServer.forward: an edited forward marks the request as modified.
            req._modified_raw = modified

    monkeypatch.setattr(proxy, "forward", _fake_forward)
    monkeypatch.setattr(proxy, "drop", lambda request_id: dropped.append(request_id))

    await pilot.click(_header_button(app, "intercept"))
    await _settle(pilot, 30, until=lambda: bool(app._proxy.intercept_enabled))
    assert app._proxy.intercept_enabled is True, "the header toggle did not enable Intercept"

    # Real HTTP storage so history facts can be asserted.
    service = app._proxy_service
    await service._storage.init_db(str(tmp_path / "proxy.db"))
    service._storage_ready = True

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
    await _settle(
        pilot,
        300,
        until=lambda: screen._intercept_req is req and not emitter.is_alive() and bool(app.query("#intercept-panel")),
    )
    emitter.join(timeout=2)
    assert not emitter.is_alive(), "EventBus emit thread did not finish"
    assert screen._intercept_req is req, "the intercepted request is not shown in the Intercept tab"
    return screen, service, forwarded, dropped


async def _edit_body_and_forward(app, pilot, screen, service, forwarded, req, *, special_clicks: int = 0) -> str:
    """Wait for the capture row, edit the body, optionally toggle Special, and click Forward."""
    captured_rows: list[dict] = []
    for _ in range(150):
        await pilot.pause()
        captured_rows = await service.get_history(limit=10)
        if captured_rows:
            break
    assert len(captured_rows) == 1, f"captured request not stored: {captured_rows}"

    panel = app.query_one("#intercept-panel", ContentPanel)
    editor = panel.content_widget
    original_text = editor.text
    assert "user=alice" in original_text, f"intercepted request not shown in editor: {original_text!r}"
    edited_text = original_text.replace("user=alice", "user=admin&role=admin")
    editor.load_text(edited_text)
    await pilot.pause()
    assert "user=admin&role=admin" in editor.text

    for _ in range(special_clicks):
        await pilot.click(_header_button(app, "special"))
        await pilot.pause()

    await pilot.click(_header_button(app, "forward"))
    await _settle(pilot, 120, until=lambda: bool(forwarded))
    assert forwarded, "Forward did not reach the proxy"
    forwarded_id, forwarded_raw = forwarded[0]
    assert forwarded_id == req.id
    assert forwarded_raw is not None, "Forward sent no modified request text"
    assert "user=admin&role=admin" in forwarded_raw, "the forwarded request does not carry the edited body"
    assert "user=alice" not in forwarded_raw, "the original body leaked into the forwarded request"
    assert screen._intercept_req is None, "the forwarded request stayed in the Intercept tab"
    return forwarded_raw


async def _finish_forward(pilot, service, req, forwarded_raw: str) -> dict | None:
    """Simulate the proxy completing the forwarded request; return the stored entry."""
    parsed = parse_http_request(forwarded_raw)
    req.method = parsed.method
    req.url = parsed.url
    req.headers = dict(parsed.headers)
    req.body = parsed.body
    req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
    req.set_state("forwarded")
    done_emitter = _emit_from_proxy_thread(
        ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
    )
    await _settle(pilot, 200, until=lambda: not done_emitter.is_alive())
    done_emitter.join(timeout=2)

    history: list[dict] = []
    for _ in range(150):
        await pilot.pause()
        history = await service.get_history(limit=10)
        if history and history[0].get("status_code") == 200:
            break
    assert len(history) == 1, f"expected one history row, got {history}"
    assert history[0]["url"].endswith("/login")
    return await service.get_full_entry(history[0]["id"])


async def _click_drop(app, pilot, screen, dropped, forwarded, req) -> None:
    await pilot.click(_header_button(app, "drop"))
    await _settle(pilot, 120, until=lambda: bool(dropped))
    assert dropped == [req.id], "Drop did not reach the proxy"
    assert forwarded == [], "Drop must not forward the request"
    assert screen._intercept_req is None, "the dropped request stayed in the Intercept tab"
    hint = app.query_one("#intercept-hint", Label)
    assert "Dropped" in str(hint.render()), f"hint does not say dropped: {hint.render()!r}"


@pytest.mark.e2e
class TestInterceptFlow:
    async def test_forward_sends_the_edited_body(self, monkeypatch, tmp_path) -> None:
        """S2: edit the body in #intercept-panel, click Forward → edited body goes out."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-login-1", "POST", "http://target.test/login", body="user=alice")
            screen, service, forwarded, _dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            await _edit_body_and_forward(app, pilot, screen, service, forwarded, req)
            assert app._exception is None
            await service.close()

    async def test_history_records_the_edited_body(self, monkeypatch, tmp_path) -> None:
        """S2: history holds only the edited body; the original never reaches history."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-login-1", "POST", "http://target.test/login", body="user=alice")
            screen, service, forwarded, _dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            forwarded_raw = await _edit_body_and_forward(app, pilot, screen, service, forwarded, req)
            entry = await _finish_forward(pilot, service, req, forwarded_raw)
            assert entry is not None
            assert "user=admin&role=admin" in (entry.get("request_body") or ""), (
                f"history kept the original request body: {entry.get('request_body')!r}"
            )
            assert "user=alice" not in (entry.get("request_body") or ""), (
                f"the original body leaked into history: {entry.get('request_body')!r}"
            )
            assert app._exception is None
            await service.close()

    async def test_special_toggle_after_edit_keeps_the_edit_on_forward(self, monkeypatch, tmp_path) -> None:
        """Editing the body then toggling Special ON must not discard the edit on Forward."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-login-special-on", "POST", "http://target.test/login", body="user=alice")
            screen, service, forwarded, _dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            forwarded_raw = await _edit_body_and_forward(app, pilot, screen, service, forwarded, req, special_clicks=1)
            assert req.was_modified is True, "the edited request must report was_modified True after Forward"
            entry = await _finish_forward(pilot, service, req, forwarded_raw)
            assert entry is not None
            body = entry.get("request_body") or ""
            assert "user=admin&role=admin" in body, f"history lost the edited body after Special ON: {body!r}"
            assert "user=alice" not in body, f"the original body leaked into history: {body!r}"
            assert app._exception is None
            await service.close()

    async def test_special_on_off_after_edit_keeps_the_edit_on_forward(self, monkeypatch, tmp_path) -> None:
        """Editing the body then toggling Special ON and OFF must not discard the edit on Forward."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-login-special-on-off", "POST", "http://target.test/login", body="user=alice")
            screen, service, forwarded, _dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            forwarded_raw = await _edit_body_and_forward(app, pilot, screen, service, forwarded, req, special_clicks=2)
            assert req.was_modified is True, "the edited request must report was_modified True after Forward"
            entry = await _finish_forward(pilot, service, req, forwarded_raw)
            assert entry is not None
            body = entry.get("request_body") or ""
            assert "user=admin&role=admin" in body, f"history lost the edited body after Special ON/OFF: {body!r}"
            assert "user=alice" not in body, f"the original body leaked into history: {body!r}"
            assert app._exception is None
            await service.close()

    async def test_unedited_special_toggle_does_not_mark_modified(self, monkeypatch, tmp_path) -> None:
        """No edit + Special ON/OFF then Forward: no modified raw and no update_request call."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-login-special-unedited", "POST", "http://target.test/login", body="user=alice")
            screen, service, forwarded, _dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            captured: list[dict] = []
            for _ in range(150):
                await pilot.pause()
                captured = await service.get_history(limit=10)
                if captured:
                    break
            assert len(captured) == 1, f"captured request not stored: {captured}"

            update_calls: list[tuple] = []
            original_update = service.update_request

            async def _spy_update(*args, **kwargs):
                update_calls.append((args, kwargs))
                return await original_update(*args, **kwargs)

            monkeypatch.setattr(service, "update_request", _spy_update)

            await pilot.click(_header_button(app, "special"))
            await pilot.pause()
            await pilot.click(_header_button(app, "special"))
            await pilot.pause()

            await pilot.click(_header_button(app, "forward"))
            await _settle(pilot, 120, until=lambda: bool(forwarded))
            assert forwarded and forwarded[0][0] == req.id, "Forward did not reach the proxy"
            assert forwarded[0][1] is None, (
                f"an unedited request with Special toggled sent a modified raw: {forwarded[0]!r}"
            )
            assert req.was_modified is False, "Special ON/OFF without edits must not mark the request modified"
            assert screen._intercept_req is None

            req.set_response(ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body="ok"))
            req.set_state("forwarded")
            done_emitter = _emit_from_proxy_thread(
                ProxyRequestCompleted(source="proxy", request_id=req.id, status_code=200, request=req)
            )
            await _settle(pilot, 200, until=lambda: not done_emitter.is_alive())
            done_emitter.join(timeout=2)

            completed: list[dict] = []
            for _ in range(150):
                await pilot.pause()
                completed = await service.get_history(limit=10)
                if completed and completed[0].get("status_code") == 200:
                    break
            assert len(completed) == 1, f"expected one completed row, got {completed}"
            entry = await service.get_full_entry(completed[0]["id"])
            assert entry is not None
            assert "user=alice" in (entry.get("request_body") or "")
            assert "user=admin&role=admin" not in (entry.get("request_body") or "")
            assert update_calls == [], f"update_request was called after an unedited Special toggle: {update_calls}"
            assert app._exception is None
            await service.close()

    async def test_drop_clears_the_intercept_tab(self, monkeypatch, tmp_path) -> None:
        """S3: click Drop → proxy.drop called, editor/hint say dropped, nothing forwarded."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-drop-1", "GET", "http://target.test/dropped")
            screen, service, forwarded, dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            await _click_drop(app, pilot, screen, dropped, forwarded, req)
            assert app._exception is None
            await service.close()

    async def test_drop_removes_the_request_from_history(self, monkeypatch, tmp_path) -> None:
        """S3: a dropped request is absent from HTTP storage."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-drop-1", "GET", "http://target.test/dropped")
            screen, service, forwarded, dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            await _click_drop(app, pilot, screen, dropped, forwarded, req)
            for _ in range(100):
                await pilot.pause()
            history = await service.get_history(limit=20)
            dropped_rows = [r for r in history if str(r.get("url", "")).endswith("/dropped")]
            assert dropped_rows == [], f"the dropped request was stored in history: {dropped_rows}"
            assert app._exception is None
            await service.close()

    async def test_intercept_request_shown_when_intercept_tab_was_never_opened(self, monkeypatch, tmp_path) -> None:
        """D2: a request captured before the Intercept body mounts is painted once it mounts."""
        from pentool.tui.screens.proxy.screen import ProxyScreen

        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            app._skip_project_guard = True
            await pilot.press("P")
            screen = None
            for _ in range(120):
                await pilot.pause()
                hits = app.query(ProxyScreen)
                if hits:
                    screen = hits.first()
                    break
            assert screen is not None, "ProxyScreen did not mount after the P hotkey"
            assert not app.query("#intercept-panel"), "the Intercept tab body must not be mounted before the capture"

            req = _new_request("req-late-mount", "POST", "http://target.test/login", body="user=alice")
            proxy = app._proxy
            assert proxy is not None, "the app did not construct a proxy facade"
            monkeypatch.setattr(type(proxy), "is_running", property(lambda _self: True))
            forwarded: list[tuple[str, str | None]] = []
            dropped: list[str] = []

            def _fake_forward(request_id, modified=None):
                forwarded.append((request_id, modified))
                if modified is not None:
                    # Mirror ProxyServer.forward: an edited forward marks the request as modified.
                    req._modified_raw = modified

            monkeypatch.setattr(proxy, "forward", _fake_forward)
            monkeypatch.setattr(proxy, "drop", lambda request_id: dropped.append(request_id))

            await pilot.click(_header_button(app, "intercept"))
            await _settle(pilot, 30, until=lambda: bool(app._proxy.intercept_enabled))
            assert app._proxy.intercept_enabled is True, "the header toggle did not enable Intercept"

            service = app._proxy_service
            await service._storage.init_db(str(tmp_path / "proxy.db"))
            service._storage_ready = True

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
            await _settle(pilot, 300, until=lambda: screen._intercept_req is req and not emitter.is_alive())
            emitter.join(timeout=2)
            assert not emitter.is_alive(), "EventBus emit thread did not finish"
            assert screen._intercept_req is req, "the intercepted request is not waiting on the Proxy screen"

            await _settle(
                pilot,
                300,
                until=lambda: (
                    bool(app.query("#intercept-panel"))
                    and "POST /login HTTP/1.1" in app.query_one("#intercept-panel", ContentPanel).content_widget.text
                ),
            )
            panel = app.query_one("#intercept-panel", ContentPanel)
            text = panel.content_widget.text
            assert "POST /login HTTP/1.1" in text, f"the late-mounted editor does not show the request: {text!r}"
            assert "Host:" in text, f"the late-mounted editor lost the headers: {text!r}"
            assert "user=alice" in text, f"the late-mounted editor lost the body: {text!r}"
            assert "(No requests waiting for intercept)" not in text, "the editor still shows the placeholder"
            assert screen._intercept_editor_synced is True, "the Intercept editor is not marked synced after the mount"
            hint = str(app.query_one("#intercept-hint", Label).render())
            assert "Intercepted" in hint and "POST" in hint, f"the hint does not agree with the editor: {hint!r}"

            await pilot.click(_header_button(app, "forward"))
            await _settle(pilot, 120, until=lambda: bool(forwarded))
            assert forwarded, "Forward did not reach the proxy"
            assert dropped == [], "Forward must not drop the request"
            forwarded_id, forwarded_modified = forwarded[0]
            assert forwarded_id == req.id
            assert forwarded_modified is None, (
                f"Forward without typing sent the unsynced editor text as an edit: {forwarded_modified!r}"
            )
            assert req.was_modified is False, "an unedited late-mount Forward must not mark the request modified"
            sent_text = str(app.query_one("#intercept-sent-req").get_text())
            assert "POST /login HTTP/1.1" in sent_text, (
                f"the Sent Request panel does not show the original request: {sent_text!r}"
            )
            assert "(No requests waiting for intercept)" not in sent_text, (
                "the Sent Request panel shows the placeholder"
            )
            assert app._exception is None
            await service.close()

    async def test_waiting_request_repainted_after_intercept_body_remount(self, monkeypatch, tmp_path) -> None:
        """D2: Intercept → HTTP History → WS History → Intercept repaints the waiting request."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-remount", "POST", "http://target.test/login", body="user=alice")
            screen, service, forwarded, dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            await _settle(
                pilot,
                300,
                until=lambda: (
                    bool(app.query("#intercept-panel"))
                    and "POST /login HTTP/1.1" in app.query_one("#intercept-panel", ContentPanel).content_widget.text
                ),
            )
            assert screen._intercept_editor_synced is True, "the Intercept editor is not synced before switching"
            subtabs = app.query_one("#proxy-subtabs")

            await pilot.click("#hdr-tab-2")
            await _settle(pilot, 200, until=lambda: subtabs.active == "tab-http-history")
            assert subtabs.active == "tab-http-history", "the HTTP History chip did not activate"

            await pilot.click("#hdr-tab-3")
            await _settle(
                pilot,
                200,
                until=lambda: subtabs.active == "tab-ws-history" and not app.query("#intercept-panel"),
            )
            assert subtabs.active == "tab-ws-history", "the WS History chip did not activate"
            assert not app.query("#intercept-panel"), "the Intercept body was not unmounted after WS History"

            await pilot.click("#hdr-tab-1")
            await _settle(
                pilot,
                200,
                until=lambda: subtabs.active == "tab-intercept" and bool(app.query("#intercept-panel")),
            )
            await _settle(
                pilot,
                300,
                until=lambda: (
                    bool(app.query("#intercept-panel"))
                    and "POST /login HTTP/1.1" in app.query_one("#intercept-panel", ContentPanel).content_widget.text
                ),
            )
            text = app.query_one("#intercept-panel", ContentPanel).content_widget.text
            assert "POST /login HTTP/1.1" in text, (
                f"the remounted Intercept editor shows the placeholder instead of the waiting request: {text!r}"
            )
            assert "Host:" in text, f"the remounted editor lost the headers: {text!r}"
            assert "user=alice" in text, f"the remounted editor lost the body: {text!r}"
            assert "(No requests waiting for intercept)" not in text, "the remounted editor shows the placeholder"
            assert screen._intercept_editor_synced is True, "the sync flag is inconsistent after the remount"

            await pilot.click(_header_button(app, "forward"))
            await _settle(pilot, 120, until=lambda: bool(forwarded))
            assert forwarded, "Forward did not reach the proxy"
            assert dropped == [], "Forward must not drop the request"
            forwarded_id, forwarded_modified = forwarded[0]
            assert forwarded_id == req.id
            assert forwarded_modified is None, (
                f"Forward without typing after the remount sent the placeholder as an edit: {forwarded_modified!r}"
            )
            assert req.was_modified is False, "an unedited Forward after the remount must not mark the request modified"
            sent_text = str(app.query_one("#intercept-sent-req").get_text())
            assert "POST /login HTTP/1.1" in sent_text, (
                f"the Sent Request panel does not show the original request: {sent_text!r}"
            )
            assert "(No requests waiting for intercept)" not in sent_text, (
                "the Sent Request panel shows the placeholder"
            )
            assert app._exception is None
            await service.close()

    async def test_special_toggle_after_drop_keeps_the_placeholder(self, monkeypatch, tmp_path) -> None:
        """D2/security: after Drop with no queue, Special must not repaint the dropped request."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(150, 42)) as pilot:
            await pilot.pause()
            req = _new_request("req-drop-special", "POST", "http://target.test/login", body="user=alice")
            screen, service, forwarded, dropped = await _intercept_a_request(app, pilot, monkeypatch, tmp_path, req)
            await _settle(
                pilot,
                300,
                until=lambda: (
                    bool(app.query("#intercept-panel"))
                    and "POST /login HTTP/1.1" in app.query_one("#intercept-panel", ContentPanel).content_widget.text
                ),
            )
            await _click_drop(app, pilot, screen, dropped, forwarded, req)
            await _settle(
                pilot,
                100,
                until=lambda: (
                    bool(app.query("#intercept-panel"))
                    and app.query_one("#intercept-panel", ContentPanel).content_widget.text
                    == "(No requests waiting for intercept)"
                ),
            )
            assert screen._intercept_req is None, "the dropped request stayed as the waiting request"
            assert screen._intercept_editor_synced is False, "the cleared editor is still marked synced"

            await pilot.click(_header_button(app, "special"))
            await _settle(pilot, 60)
            text = app.query_one("#intercept-panel", ContentPanel).content_widget.text
            assert text == "(No requests waiting for intercept)", (
                f"Special repainted the dropped request into the cleared editor: {text!r}"
            )
            assert "POST /login" not in text and "user=alice" not in text, (
                f"the dropped request leaked into the editor after Special: {text!r}"
            )
            assert screen._intercept_editor_synced is False, "the editor was marked synced after Drop + Special"
            assert app._exception is None
            await service.close()
