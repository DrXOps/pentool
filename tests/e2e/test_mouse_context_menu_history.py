"""E2E scenarios M7/S5/S18 (+ M2 hardened): Proxy history context menu and hand-offs.

History rows are seeded through the real `ProxyService`/`HttpStorage` (never by
poking `screen._http.rows`), right-clicks are real `pilot.click(..., button=3)`
on `#request-list`, and menu items are clicked in the mounted `ContextMenu`.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from textual.widgets import ContentSwitcher, Input

from pentool.api.proxy_api import InterceptedRequest
from pentool.tui.app import PentoolApp
from pentool.tui.screens.proxy.screen import ProxyScreen
from pentool.tui.screens.repeater.screen import RepeaterScreen
from pentool.tui.widgets.context_menu import ContextMenu
from pentool.tui.widgets.request_editor import HttpView
from pentool.utils.parser import ParsedResponse


def _require_scanner_screen() -> None:
    """Skip only the Scanner-specific test when the PRO tree is not checked out."""
    try:
        from pentool.tui.screens.scanner.screen import ScannerScreen  # noqa: F401
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("pentool.tui.screens.scanner"):
            pytest.skip("PRO tree not checked out")
        raise


async def _settle(pilot, frames: int = 120, until=None) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause()


async def _seed_history(app, tmp_path) -> list[int]:
    """Put two complete exchanges into real HTTP storage; returns row ids."""
    service = app._proxy_service
    await service._storage.init_db(str(tmp_path / "history.db"))
    service._storage_ready = True
    rows: list[int] = []
    for rid, method, path, body, resp_body in (
        (1, "GET", "/item/1", "", "body-1"),
        (2, "POST", "/item/2", "payload=two", "body-2"),
    ):
        req = InterceptedRequest(
            id=f"seed-{rid}",
            method=method,
            url=f"http://target.test{path}",
            headers={"Host": "target.test", "Content-Type": "application/x-www-form-urlencoded"},
            body=body,
            timestamp=datetime.now(timezone.utc),
            response=ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body=resp_body),
        )
        row_id = await service.store_request(req)
        assert row_id is not None
        rows.append(row_id)
    return rows


async def _open_proxy_with_history(pilot, expected_rows: int = 2):
    """Open Proxy and wait until HTTP History loaded the seeded rows from storage."""
    app = pilot.app
    app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("P")
    screen = None
    for _ in range(150):
        await pilot.pause()
        hits = app.query(ProxyScreen)
        if hits:
            screen = hits.first()
            break
    assert screen is not None, "ProxyScreen did not mount after the P hotkey"
    await _settle(
        pilot,
        200,
        until=lambda: bool(app.query("#request-list")) and len(screen._http.rows) >= expected_rows,
    )
    assert len(screen._http.rows) == expected_rows, f"history rows not loaded from storage: {screen._http.rows}"
    assert screen._http.rows[0]["id"] != screen._http.rows[1]["id"]
    return screen


def _menu_item(app, label: str):
    menu = app.query_one(ContextMenu)
    for widget in menu.query(".ctx-item"):
        if str(widget.render()).strip() == label:
            return widget
    labels = [str(w.render()).strip() for w in menu.query(".ctx-item")]
    raise AssertionError(f"menu item {label!r} not found; menu has {labels}")


async def _open_row_menu(pilot, row_offset_y: int = 2) -> ContextMenu:
    app = pilot.app
    await pilot.click("#request-list", offset=(4, row_offset_y), button=3)
    await _settle(pilot, 120, until=lambda: bool(app.query(ContextMenu)))
    assert app.query(ContextMenu), "right-click did not open the context menu"
    return app.query_one(ContextMenu)


@pytest.mark.e2e
class TestHistoryContextMenu:
    async def test_right_click_row_opens_menu_and_send_to_repeater(self, tmp_path) -> None:
        """M7: right-click row 2 → menu → Send to Repeater opens Repeater with that request."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            await _seed_history(app, tmp_path)
            screen = await _open_proxy_with_history(pilot)
            row2 = screen._http.rows[1]["id"]
            assert str(screen._http.rows[1]["url"]).endswith("/item/2")

            menu = await _open_row_menu(pilot, row_offset_y=2)
            labels = [str(w.render()).strip() for w in menu.query(".ctx-item")]
            for expected in ("Send to Repeater", "Send to Intruder", "Send to Scanner"):
                assert expected in labels, f"context menu is missing {expected!r}: {labels}"
            assert screen._selected_req_id == row2

            await pilot.click(_menu_item(app, "Send to Repeater"))
            await _settle(
                pilot,
                300,
                until=lambda: (
                    app.module_screen("repeater") is not None
                    and app.query_one(ContentSwitcher).current == "screen-repeater"
                ),
            )
            assert app.query_one(ContentSwitcher).current == "screen-repeater"
            repeater = app.module_screen("repeater")
            assert isinstance(repeater, RepeaterScreen)
            tab_id = repeater._active_tab_id
            assert tab_id, "Repeater opened without an active tab"
            text = ""
            for _ in range(200):
                await pilot.pause()
                try:
                    text = repeater._editor(tab_id).get_text()
                except Exception:  # noqa: BLE001 - the editor body mounts a frame later
                    text = ""
                if "item/2" in text:
                    break
            assert "POST /item/2 HTTP/1.1" in text, f"Repeater tab does not hold the request: {text!r}"
            assert "payload=two" in text, f"the request body did not reach Repeater: {text!r}"
            assert app._exception is None
            await app._proxy_service.close()

    async def test_escape_closes_menu_and_keeps_the_screen(self, tmp_path) -> None:
        """M7: Esc closes the context menu, Proxy History stays on screen."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            await _seed_history(app, tmp_path)
            await _open_proxy_with_history(pilot)
            await _open_row_menu(pilot, row_offset_y=2)

            await pilot.press("escape")
            await _settle(pilot, 60, until=lambda: not app.query(ContextMenu))
            assert not app.query(ContextMenu), "Esc did not close the context menu"
            assert app.query_one(ContentSwitcher).current == "screen-proxy"
            assert app.query("#request-list"), "the history table disappeared after closing the menu"
            assert app._exception is None
            await app._proxy_service.close()

    async def test_ctrl_r_opens_new_tab_and_keeps_the_users_tab(self, tmp_path) -> None:
        """S5: Ctrl+R on the selected row opens a new Repeater tab; the user's tab is untouched."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            app._skip_project_guard = True
            await pilot.press("R")
            repeater = None
            for _ in range(150):
                await pilot.pause()
                hits = app.query(RepeaterScreen)
                if hits:
                    repeater = hits.first()
                    break
            assert repeater is not None, "Repeater did not mount"
            for _ in range(150):
                await pilot.pause()
                try:
                    text = repeater._editor().get_text()
                except Exception:  # noqa: BLE001 - editor body mounts a frame later
                    text = ""
                if "GET / HTTP/1.1" in text:
                    break
            first_id = repeater._active_tab_id
            assert first_id
            repeater._editor().load_raw("GET /mine HTTP/1.1\r\nHost: me.example\r\n\r\n")
            await _settle(
                pilot,
                100,
                until=lambda: "GET /mine" in repeater._editor(first_id).get_text(),
            )
            first_text = repeater._editor(first_id).get_text()
            assert "GET /mine" in first_text

            await _seed_history(app, tmp_path)
            proxy = await _open_proxy_with_history(pilot)
            row2 = proxy._http.rows[1]["id"]
            await pilot.click("#request-list", offset=(4, 2))
            await _settle(pilot, 100, until=lambda: proxy._selected_req_id == row2)
            assert proxy._selected_req_id == row2

            await pilot.press("ctrl+r")
            await _settle(
                pilot,
                300,
                until=lambda: app.query_one(ContentSwitcher).current == "screen-repeater" and len(repeater._tabs) >= 2,
            )
            assert app.query_one(ContentSwitcher).current == "screen-repeater"
            assert len(repeater._tabs) == 2, f"expected the user tab + a new tab, got {len(repeater._tabs)}"
            new_id = repeater._active_tab_id
            assert new_id and new_id != first_id, "the new tab was not activated"
            text = ""
            for _ in range(200):
                await pilot.pause()
                try:
                    text = repeater._editor(new_id).get_text()
                except Exception:  # noqa: BLE001
                    text = ""
                if "item/2" in text:
                    break
            assert "POST /item/2 HTTP/1.1" in text, f"the new tab does not hold the proxy request: {text!r}"
            assert "GET /mine" in repeater._editor(first_id).get_text(), "the user's first tab was overwritten"
            assert app._exception is None
            await app._proxy_service.close()

    async def test_menu_send_to_intruder_opens_intruder_with_payload(self, tmp_path) -> None:
        """S18: menu → Send to Intruder → Intruder opens with the request template."""
        from pentool.tui.screens.intruder.screen import IntruderScreen

        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            await _seed_history(app, tmp_path)
            await _open_proxy_with_history(pilot)
            await _open_row_menu(pilot, row_offset_y=2)

            await pilot.click(_menu_item(app, "Send to Intruder"))
            await _settle(
                pilot,
                300,
                until=lambda: (
                    app.module_screen("intruder") is not None
                    and app.query_one(ContentSwitcher).current == "screen-intruder"
                ),
            )
            assert app.query_one(ContentSwitcher).current == "screen-intruder"
            intruder = app.module_screen("intruder")
            assert isinstance(intruder, IntruderScreen)
            template = ""
            for _ in range(250):
                await pilot.pause()
                tab = intruder._active_tab
                if tab is None:
                    continue
                try:
                    template = intruder._template_editor(tab).get_text()
                except Exception:  # noqa: BLE001 - tab body mounts a frame later
                    template = ""
                if "item/2" in template:
                    break
            assert "POST /item/2 HTTP/1.1" in template, f"Intruder template does not hold the request: {template!r}"
            assert "payload=two" in template, f"the request body did not reach Intruder: {template!r}"
            assert app._exception is None
            await app._proxy_service.close()

    async def test_menu_send_to_scanner_opens_scanner_with_host(self, tmp_path, monkeypatch) -> None:
        """S18: menu → Send to Scanner → Scanner opens with the row's host as target."""
        _require_scanner_screen()
        from pentool.core.license import LicenseInfo

        pro = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])
        monkeypatch.setattr("pentool.core.license.get_session_license", lambda: pro)
        from pentool.tui.screens.scanner.screen import ScannerScreen

        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            await _seed_history(app, tmp_path)
            await _open_proxy_with_history(pilot)
            await _open_row_menu(pilot, row_offset_y=2)
            assert str(app.query_one(ProxyScreen)._http.rows[1]["host"]) == "target.test"

            await pilot.click(_menu_item(app, "Send to Scanner"))
            await _settle(
                pilot,
                350,
                until=lambda: (
                    app.module_screen("scanner") is not None
                    and app.query_one(ContentSwitcher).current == "screen-scanner"
                ),
            )
            assert app.query_one(ContentSwitcher).current == "screen-scanner"
            scanner = app.module_screen("scanner")
            assert isinstance(scanner, ScannerScreen)
            target_value = ""
            for _ in range(250):
                await pilot.pause()
                tid = scanner._active_tab_id
                if not tid:
                    continue
                try:
                    target_value = scanner.query_one(f"#target-input-{tid}", Input).value
                except Exception:  # noqa: BLE001 - tab body mounts a frame later
                    target_value = ""
                if target_value:
                    break
            assert target_value == "https://target.test", f"Scanner target is {target_value!r}"
            assert app._exception is None
            await app._proxy_service.close()

    async def test_click_history_row_loads_details_from_storage(self, tmp_path) -> None:
        """M2 (hardened): rows come from HttpStorage; clicking row 2 loads its details."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            await _seed_history(app, tmp_path)
            screen = await _open_proxy_with_history(pilot)
            assert [r["id"] for r in screen._http.rows] == [1, 2]

            await pilot.click("#request-list", offset=(4, 2))
            await _settle(pilot, 200, until=lambda: screen._rendered_entry is not None)
            assert screen._rendered_entry is not None
            assert screen._rendered_entry.get("id") == 2
            assert str(screen._rendered_entry.get("url", "")).endswith("/item/2")
            request_text = app.query_one("#req-editor", HttpView).get_text()
            response_text = app.query_one("#resp-viewer", HttpView).get_text()
            assert "POST /item/2 HTTP/1.1" in request_text, f"request panel not filled: {request_text!r}"
            assert "payload=two" in request_text, f"request body missing in details: {request_text!r}"
            assert "200" in response_text and "body-2" in response_text, f"response panel not filled: {response_text!r}"
            assert app._exception is None
            await app._proxy_service.close()
