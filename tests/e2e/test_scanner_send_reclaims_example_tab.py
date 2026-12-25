"""BUG-44: "Send to Scanner" must end up in exactly one scanner tab holding the request.

Owner report (2026-12-17): sending a request to the Scanner opened the first, active tab
with the example target, while the request landed in a second tab. The unit test in
`tests/unit/tui/test_scanner_claim_pristine.py` calls `action_new_tab` directly, so the
real entry point (`PentoolApp.on_send_to_scanner` / `on_send_host_to_scanner`) was never
exercised: the app handler also mounts the screen, switches to it and may race the tab
restore.

These tests drive the real app handlers and assert the observable result: one scanner tab
remains, it is the active one and it holds the request.
"""

from __future__ import annotations

import pytest
from textual.widgets import Input

from pentool.core.license import LicenseInfo
from pentool.tui.app import PentoolApp
from pentool.tui.messages import SendHostToScanner, SendToScanner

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
    """No restored tabs/history from the developer's machine."""
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))


async def _settle(pilot, frames: int = 120, until=None) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause()


def _pane_ids(screen: ScannerScreen) -> list[str]:
    return [pane.id for pane in screen.query("#scanner-tabs TabPane") if pane.id is not None]


def _target_value(screen: ScannerScreen) -> str:
    tid = screen._active_tab_id
    if not tid:
        return ""
    try:
        return screen.query_one(f"#target-input-{tid}", Input).value
    except Exception:  # noqa: BLE001 — the tab body mounts a frame later
        return ""


@pytest.mark.asyncio
async def test_send_to_scanner_through_the_app_handler_reclaims_the_example_tab() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()

        await app.on_send_to_scanner(SendToScanner("https://target.example/login"))

        screen = app.module_screen("scanner")
        await _settle(
            pilot,
            until=lambda: (
                screen is not None
                and screen._active_tab_id is not None
                and _target_value(screen) == "https://target.example/login"
            ),
        )
        assert screen is not None, "the handler did not mount the Scanner screen"
        assert len(screen._tabs) == 1, f"expected one scanner tab, got {len(screen._tabs)}"
        assert len(_pane_ids(screen)) == 1, "the example tab survived next to the request tab"
        assert _target_value(screen) == "https://target.example/login"


@pytest.mark.asyncio
async def test_send_host_to_scanner_through_the_app_handler_reclaims_the_example_tab() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()

        await app.on_send_host_to_scanner(SendHostToScanner("host.example"))

        screen = app.module_screen("scanner")
        await _settle(
            pilot,
            until=lambda: (
                screen is not None
                and screen._active_tab_id is not None
                and _target_value(screen) == "https://host.example"
            ),
        )
        assert screen is not None, "the handler did not mount the Scanner screen"
        assert len(screen._tabs) == 1, f"expected one scanner tab, got {len(screen._tabs)}"
        assert len(_pane_ids(screen)) == 1, "the example tab survived next to the request tab"
        assert _target_value(screen) == "https://host.example"
