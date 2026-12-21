"""Scenario M2 (mouse): click a Proxy HTTP History row and see its details.

The click is a real Pilot mouse click on the table; after the 0.25 s highlight
debounce the detail panes must show the clicked row's entry, and switching to
another row must replace it without an exception.

Row offsets: the table header is row -1, the first data row is offset y=1, the
second is y=2. The cursor starts on the first row, so clicking it is a no-op —
the scenario clicks the SECOND row first, then the FIRST.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from pentool.tui.app import PentoolApp


async def _open_proxy(pilot) -> None:
    pilot.app._skip_project_guard = True
    pilot.app._switch_to("proxy")
    for _ in range(20):
        await pilot.pause()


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


async def _settle(pilot, frames: int = 40) -> None:
    for _ in range(frames):
        await pilot.pause(0.05)


@pytest.mark.e2e
class TestMouseHistoryRow:
    async def test_click_row_loads_details(self) -> None:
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
            await pilot.pause()

            # Click the second row: details must show item/2.
            await pilot.click("#request-list", offset=(4, 2))
            await _settle(pilot)
            assert app._exception is None
            assert screen._rendered_entry is not None
            assert screen._rendered_entry.get("id") == 2
            assert str(screen._rendered_entry.get("url", "")).endswith("item/2")

            # Click the first row: details must switch to item/1.
            await pilot.click("#request-list", offset=(4, 1))
            await _settle(pilot)
            assert app._exception is None
            assert screen._rendered_entry is not None
            assert screen._rendered_entry.get("id") == 1
            assert str(screen._rendered_entry.get("url", "")).endswith("item/1")

            # Click the same row again: no exception, details stay.
            await pilot.click("#request-list", offset=(4, 1))
            await _settle(pilot)
            assert app._exception is None
            assert screen._rendered_entry.get("id") == 1
