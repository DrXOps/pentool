"""BUG-44: "Send to Scanner" replaces the untouched example tab, it does not sit next to it.

Owner report (2026-12-17): sending a request to the Scanner opened the first, active tab with
the example target, while the request landed in a second tab. The base panel already knew how
to reclaim the example tab (`TabbedContentPanel.claim_or_create`); the Scanner's pristine
predicate read `state.target`, an attribute `_ScanTabState` never had, so the predicate raised
(swallowed as "predicate failed"), the example tab was never reclaimed and the user was left
on the empty first tab.

The predicate now lives in `ScannerScreen._is_pristine_scan_tab` and answers from the real
state fields. These tests pin both halves: the untouched tab is replaced, and a tab that
already holds user work survives.
"""

from __future__ import annotations

import pytest
from textual.widgets import Input

from pentool.core.license import LicenseInfo
from pentool.tui.app import PentoolApp

# Scanner is PRO: the core CI job has no `pro/` checkout (same guard as the other Scanner tests).
try:
    from pentool.tui.screens.scanner.screen import ScannerScreen, _ScanTabState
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


async def _wait(predicate, pilot, frames: int = 120) -> None:
    for _ in range(frames):
        if predicate():
            return
        await pilot.pause()
    raise AssertionError("state did not arrive in 120 frames")


def _pane_ids(screen: ScannerScreen) -> list[str]:
    return [pane.id for pane in screen.query("#scanner-tabs TabPane") if pane.id is not None]


async def _open_scanner(pilot) -> ScannerScreen:
    await pilot.pause()
    pilot.app.action_switch_module("scanner")
    for _ in range(120):
        await pilot.pause()
        screen = pilot.app.module_screen("scanner")
        if screen is not None and screen._active_tab_id is not None:
            return screen
    raise AssertionError("Scanner screen did not mount with an active tab")


@pytest.mark.asyncio
async def test_send_to_scanner_replaces_the_untouched_example_tab() -> None:
    """An untouched example tab is reclaimed: one tab remains and it holds the request."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        example_id = screen._active_tab_id
        assert example_id is not None
        assert len(screen._tabs) == 1

        screen.action_new_tab(initial_url="https://target.example", claim_pristine=True)
        await _wait(lambda: len(screen._tabs) == 1 and screen._active_tab_id != example_id, pilot)

        def _target_typed() -> bool:
            try:
                return bool(screen.query_one(f"#target-input-{screen._active_tab_id}", Input).value)
            except Exception:  # noqa: BLE001 — the tab body mounts a frame later
                return False

        await _wait(_target_typed, pilot)

        assert example_id not in [tab.tab_id for tab in screen._tabs], (
            "the untouched example tab survived: the request landed in a second tab"
        )
        assert len(_pane_ids(screen)) == 1, "exactly one tab must remain — the one with the request"
        active = screen._active_tab
        assert active is not None and active.pending_target == ""  # consumed by the mounted Input


@pytest.mark.asyncio
async def test_a_tab_with_typed_target_is_not_reclaimed() -> None:
    """The user's own work is never thrown away by an incoming request."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        first_id = screen._active_tab_id
        assert first_id is not None
        field = screen.query_one(f"#target-input-{first_id}", Input)
        field.value = "https://mine.example"
        await pilot.pause()

        screen.action_new_tab(initial_url="https://other.example", claim_pristine=True)
        await _wait(lambda: len(screen._tabs) == 2, pilot)

        assert first_id in [tab.tab_id for tab in screen._tabs]
        assert screen._active_tab_id != first_id


def test_pristine_predicate_answers_from_real_state_fields() -> None:
    """The predicate must not depend on `_ScanTabState` attributes that do not exist.

    Regression for the original failure: `state.target` raised on every check, the panel
    swallowed it and the example tab was never reclaimed.
    """
    state = _ScanTabState("scan-tab-1", "Scan 1")
    assert state.req_sent == 0 and state.ai_actions == 0
    # A plain screen object is enough: only `_is_pristine_scan_tab` and its query are used.
    screen = ScannerScreen.__new__(ScannerScreen)

    def _no_input(*_a, **_k):
        raise LookupError("not mounted")

    screen.query_one = _no_input  # type: ignore[method-assign]

    assert screen._is_pristine_scan_tab(state) is True

    state.req_sent = 1
    assert screen._is_pristine_scan_tab(state) is False, "a scanned tab is not scaffolding"
    state.req_sent = 0
    state.ai_actions = 1
    assert screen._is_pristine_scan_tab(state) is False
    state.ai_actions = 0
    state.pending_target = "https://pending.example"
    assert screen._is_pristine_scan_tab(state) is False
    state.pending_target = ""
    state.rows = [object()]
    assert screen._is_pristine_scan_tab(state) is False
