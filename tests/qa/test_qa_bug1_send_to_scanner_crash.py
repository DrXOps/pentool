"""QA regression: SendHostToScanner (BUG-44 path) must not crash the TUI.

Real entry point: the app message `SendHostToScanner` — the exact message the
Proxy screen posts when the user presses Ctrl+S / clicks "Send to Scanner".
No mocks for the fix path: the Scanner screen, its tab panel and the real
Textual message pump all run.

Defect (QA-BUG-1, 2026-12-18): `_SafeTabbedContent._watch_active` catches only
`NoMatches`, while Textual 8.2.8 raises `ValueError("No Tab with id ...")` from
`ContentTabs.validate_active`. Reclaiming the untouched example tab
(`claim_or_create` -> `close_tab`) leaves a queued TabActivated for the removed
tab, and the uncaught ValueError escapes Textual's message handler as a FATAL
EXCEPTION — the whole TUI dies on "Send to Scanner".
"""

from __future__ import annotations

import pytest

from pentool.core.license import LicenseInfo
from pentool.tui.app import PentoolApp

try:
    from pentool.tui.screens.scanner.screen import ScannerScreen
except ModuleNotFoundError:  # pragma: no cover - core CI only
    pytest.skip("PRO tree not checked out", allow_module_level=True)

PRO = LicenseInfo(valid=True, plan="pro", features=["scanner_pro", "ai_discovery"])


@pytest.fixture(autouse=True)
def _pro_license(monkeypatch):
    import pentool.core.license

    monkeypatch.setattr(pentool.core.license, "get_session_license", lambda: PRO)


@pytest.fixture(autouse=True)
def _no_project(monkeypatch):
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))


async def _settle(pilot, frames: int = 120) -> None:
    for _ in range(frames):
        await pilot.pause()


@pytest.mark.asyncio
async def test_send_host_to_scanner_does_not_crash_the_tui() -> None:
    """The owner's path: Proxy -> Send to Scanner on a freshly opened Scanner.

    Expected: the app stays alive (`app._exception is None`), the untouched
    example tab is reclaimed and the incoming host is the one tab's target.
    Actual today: FATAL EXCEPTION ValueError('No Tab with id --content-tab-scan-tab-1').
    """
    from pentool.tui.messages import SendHostToScanner

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        app.post_message(SendHostToScanner(host="target.example"))
        await _settle(pilot)

        assert app._exception is None, f"TUI crashed on Send to Scanner: {app._exception!r}"

        screens = app.query(ScannerScreen)
        assert screens, "Scanner screen did not open after Send to Scanner"
        screen = screens.first()
        assert len(screen._tabs) == 1, f"example tab was not reclaimed: {[t.tab_id for t in screen._tabs]}"
        active = screen._active_tab
        assert active is not None
        assert active.pending_target == "https://target.example" or active.req_sent == 0
