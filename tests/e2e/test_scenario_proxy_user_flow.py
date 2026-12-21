"""Scenario Q18 (e2e): Proxy user flow — tab, chips, history rows, toggle.

Drives the real TUI with Pilot at 140x40: switch to the Proxy module via the
header tab, switch the three sub-tab chips, load two seeded HTTP history rows
by clicking them, and toggle the intercept button.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from pentool.tui.app import PentoolApp


async def _open_proxy(pilot) -> None:
    """Open Proxy via the header tab, bypassing the project guard."""
    pilot.app._skip_project_guard = True
    await pilot.click("#tab-proxy")
    for _ in range(20):
        await pilot.pause(0.05)


async def _settle(pilot, frames: int = 40) -> None:
    for _ in range(frames):
        await pilot.pause(0.05)


def _entry(rid: int) -> dict:
    return {
        "id": rid,
        "method": "GET",
        "url": f"http://target.test/item/{rid}",
        "host": "target.test",
        "status": 200,
        "request_headers": {"Host": "target.test"},
        "request_body": "",
        "response_headers": {},
        "response_body": f"body-{rid}",
    }


@pytest.mark.e2e
class TestProxyUserFlow:
    async def test_click_proxy_tab_activates_module(self) -> None:
        app = PentoolApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await _open_proxy(pilot)
            assert app._exception is None
            # The Proxy module is mounted after clicking the header tab.
            assert app.query_one("#proxy-subtabs") is not None
            # Assert the active module when the app tracks it.
            if hasattr(app, "_active_module"):
                assert app._active_module == "proxy"
            await _settle(pilot, frames=10)
            assert app._exception is None

    async def test_subtab_chips_switch_active_tab(self) -> None:
        app = PentoolApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await _open_proxy(pilot)
            subtabs = app.query_one("#proxy-subtabs")

            await pilot.click("#hdr-tab-1")
            await pilot.pause(0.1)
            assert app._exception is None
            assert subtabs.active == "tab-intercept"

            await pilot.click("#hdr-tab-3")
            await pilot.pause(0.1)
            assert app._exception is None
            assert subtabs.active == "tab-ws-history"

            await pilot.click("#hdr-tab-2")
            await pilot.pause(0.1)
            assert app._exception is None
            assert subtabs.active == "tab-http-history"

    async def test_click_history_rows_updates_details(self) -> None:
        app = PentoolApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await _open_proxy(pilot)
            from pentool.tui.screens.proxy.screen import ProxyScreen

            screen = app.query_one(ProxyScreen)
            screen._http.rows = [
                {"id": 1, "host": "target.test", "method": "GET", "url": "http://target.test/item/1", "status": 200},
                {"id": 2, "host": "target.test", "method": "GET", "url": "http://target.test/item/2", "status": 200},
            ]
            screen._reload_http_history_on_switch()
            screen._proxy_service.get_full_entry = AsyncMock(side_effect=lambda rid: _entry(rid))
            screen._proxy_service.is_storage_ready = lambda: True
            # Make sure HTTP History is the visible tab before clicking rows.
            app.query_one("#proxy-subtabs").active = "tab-http-history"
            await pilot.pause(0.1)

            # Header is offset y=0: first row y=1, second row y=2.
            await pilot.click("#request-list", offset=(4, 2))
            await _settle(pilot)
            assert app._exception is None
            assert screen._rendered_entry is not None
            assert screen._rendered_entry.get("id") == 2

            await pilot.click("#request-list", offset=(4, 1))
            await _settle(pilot)
            assert app._exception is None
            assert screen._rendered_entry is not None
            assert screen._rendered_entry.get("id") == 1

    async def test_click_intercept_toggle_changes_state(self) -> None:
        app = PentoolApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await _open_proxy(pilot)
            buttons = [btn for btn in app.query("#hdr-state-1, #hdr-state-2") if btn.data_action == "intercept"]
            assert buttons, "intercept toggle missing from the header state zone"
            initial = app._proxy_api.get_intercept()
            await pilot.click(buttons[0])
            await _settle(pilot, frames=20)
            assert app._exception is None
            assert app._proxy_api.get_intercept() != initial
