"""B-9: the Scanner's live-status line was a phantom widget.

`#scan-live-status-{tab}` was never created, yet `_on_request_sent`,
`_reset_live_status` and `_on_scan_done` still wrote to it. The earlier "fix"
only wrapped those writes in `try/except NoMatches: pass`, which hid the dead
code instead of removing it. The line now lives in the stats card as
`#scan-activity-{tab}` (current check / last payload / Idle|DONE|PAUSED), and
the lookup checks for the widget instead of swallowing NoMatches.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.widgets import Static

from pentool.core.license import LicenseInfo
from pentool.tui.app import PentoolApp

try:
    from pentool.tui.screens.scanner.screen import ScannerScreen
except ModuleNotFoundError:  # pragma: no cover - core CI only
    pytest.skip("PRO tree not checked out", allow_module_level=True)

SCREEN = Path(__file__).resolve().parents[2] / "pro" / "pentool" / "tui" / "screens" / "scanner" / "screen.py"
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


def _text(screen: ScannerScreen, widget_id: str) -> str:
    return str(screen.query_one(f"#{widget_id}", Static).render())


def test_the_screen_never_queries_the_phantom_live_status_widget() -> None:
    source = SCREEN.read_text(encoding="utf-8")

    assert "scan-live-status" not in source, "the dead live-status widget is queried again"


@pytest.mark.asyncio
async def test_stats_update_path_does_not_raise() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        state = screen._active_tab
        assert state is not None
        tab_id = state.tab_id

        # The stats fields come from the tab counters; the activity line follows
        # the request that just went out. Neither may raise.
        screen._on_request_sent(tab_id, 137, 4, "sql_injection", "id", "https://example.com/?id=1", "' OR 1=1")
        state.req_sent = 137
        state.ai_actions = 2
        screen._refresh_scan_stats(tab_id)

        assert "137" in _text(screen, f"scan-requests-{tab_id}")
        activity = _text(screen, f"scan-activity-{tab_id}")
        assert "SQL INJECTION" in activity, "current check name is not shown"
        assert "OR 1=1" in activity, "last payload is not shown"


@pytest.mark.asyncio
async def test_activity_line_is_idle_reset_and_done_paused() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        state = screen._active_tab
        assert state is not None
        tab_id = state.tab_id

        screen._reset_live_status(tab_id)
        assert "Idle" in _text(screen, f"scan-activity-{tab_id}")

        screen._on_request_sent(tab_id, 5, 2, "xss", "q", "https://example.com/?q=1", "<script>")
        assert "XSS" in _text(screen, f"scan-activity-{tab_id}")

        state.scanning = True
        screen._on_scan_done()
        assert "DONE" in _text(screen, f"scan-activity-{tab_id}")

        state.scanning = True
        state.paused = True
        screen._on_scan_done()
        assert "PAUSED" in _text(screen, f"scan-activity-{tab_id}")


@pytest.mark.asyncio
async def test_missing_activity_widget_is_checked_not_swallowed() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)

        # A tab body that does not exist yet has no activity line; the lookup
        # checks for the widget and returns instead of raising NoMatches.
        assert screen._set_scan_activity("no-such-tab", "[bold]SQLI[/bold]") is None
