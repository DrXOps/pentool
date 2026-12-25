"""BUG-40: the Scanner's "Requests" / speed stats must show the real counters.

The stats card read `request_count` — an attribute `_ScanTabState` never had — so
labels stayed at 0 for a whole scan. The real counter is `req_sent` (bumped in
`_on_request_sent`); the card now repaints from one periodic timer (replaced per
Start, stopped on pause/idle/unmount).
"""

from __future__ import annotations

import pytest
from textual.widgets import Static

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


def _text(screen: ScannerScreen, widget_id: str) -> str:
    return str(screen.query_one(f"#{widget_id}", Static).render())


@pytest.mark.asyncio
async def test_stats_card_reads_the_real_counters() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        state = screen._active_tab
        assert state is not None
        tab_id = state.tab_id

        state.req_sent = 137
        state.req_per_sec = 12.5
        screen._refresh_scan_stats(tab_id)

        assert "137" in _text(screen, f"scan-requests-{tab_id}"), "Requests did not follow req_sent"
        assert "12.5" in _text(screen, f"scan-speed-{tab_id}")
        assert not [node for node in screen.query("*") if node.id and node.id.startswith("scan-ai-")], (
            "AI counter row must be gone"
        )


@pytest.mark.asyncio
async def test_a_running_scan_has_one_periodic_stats_timer() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        state = screen._active_tab
        assert state is not None
        state.scanning = True

        screen._set_scan_running_ui()
        first_timer = screen._stats_timer
        assert first_timer is not None, "a running scan must repaint its stats periodically"

        # Starting again replaces the handle instead of stacking timers (Recon's rule).
        screen._set_scan_running_ui()
        assert screen._stats_timer is not None and screen._stats_timer is not first_timer

        # The tick repaints the counters of a live tab.
        state.req_sent = 250
        screen._tick_scan_stats()
        assert "250" in _text(screen, f"scan-requests-{state.tab_id}")

        screen._set_scan_idle_ui()
        assert screen._stats_timer is None, "an idle scan must not keep ticking"
