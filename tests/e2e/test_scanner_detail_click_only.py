"""BUG-46: the Scanner details panel opens only on user click/select, Escape hides it.

Adding a row moves the table cursor, which fires ``RowHighlighted``; that used to open
the details panel by itself. Highlighting must stay inert — only ``RowSelected``
(click / Enter) opens the panel, and ``action_hide_detail`` (Escape) closes it again.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pentool.core.license import LicenseInfo
from pentool.tui.app import PentoolApp

try:
    from pentool.tui.screens.scanner.screen import ScannerScreen
except ModuleNotFoundError:  # pragma: no cover - core CI only
    pytest.skip("PRO tree not checked out", allow_module_level=True)

PRO = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])


@pytest.fixture(autouse=True)
def _pro_license(monkeypatch):
    import pentool.core.license

    monkeypatch.setattr(pentool.core.license, "get_session_license", lambda: PRO)


@pytest.fixture(autouse=True)
def _no_project(monkeypatch):
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))


async def _open_scanner(pilot) -> ScannerScreen:
    await pilot.pause()
    pilot.app.action_switch_module("scanner")
    for _ in range(120):
        await pilot.pause()
        screen = pilot.app.module_screen("scanner")
        if screen is not None and screen._active_tab_id is not None:
            return screen
    raise AssertionError("Scanner screen did not mount with an active tab")


def _finding():
    return SimpleNamespace(
        url="https://example.com/?q=1",
        method="GET",
        request_raw="GET /?q=1 HTTP/1.1\r\nHost: example.com\r\n\r\n",
        response_raw="HTTP/1.1 200 OK\r\n\r\nhello",
        payload="OR 1=1",
        xsspwn="",
        check="sqli",
        severity="HIGH",
    )


@pytest.mark.asyncio
async def test_row_highlighted_does_not_open_detail(monkeypatch) -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        screen._rows = [_finding()]
        calls = []
        monkeypatch.setattr(screen, "_show_detail", lambda finding: calls.append(finding))

        screen.on_data_table_row_highlighted(SimpleNamespace(cursor_row=0))

        assert calls == [], "row highlight must not open the details panel"
        assert screen._detail_panel_open is False


@pytest.mark.asyncio
async def test_row_selected_opens_detail(monkeypatch) -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        finding = _finding()
        screen._rows = [finding]
        calls = []
        monkeypatch.setattr(screen, "_show_detail", lambda f: calls.append(f))

        screen.on_data_table_row_selected(SimpleNamespace(cursor_row=0))

        assert calls == [finding], "click/Enter must open the details panel"


@pytest.mark.asyncio
async def test_action_hide_detail_hides_the_panel() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        screen._show_detail(_finding())
        assert screen._detail_panel_open is True
        panel = screen.query_one(f"#detail-panel-{screen._active_tab_id}")
        assert panel.display is True

        screen.action_hide_detail()

        assert screen._detail_panel_open is False
        assert panel.display is False
        assert panel.styles.height is not None and panel.styles.height.value == 0
