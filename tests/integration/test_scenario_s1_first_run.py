"""Scenario S1 (first run): launch -> project -> Proxy -> Repeater -> Target.

Plan: pentool/develop/plans/integration-scenarios.md, scenario S1
("First run: intercept -> Repeater -> Intruder -> Target -> save").
Covers the headless-runnable head of S1: steps 1, 4, 5, 13, 29.
The network-dependent middle of S1 (proxy intercept, Intruder attack, CSV
export) needs the HTTP stub and is covered by other files.

Driven through the real PentoolApp with Textual Pilot: key presses on the real
widget ids, no mocking of the screen or the tab panel.

Invariant after every step (from the plan): app._exception is None and exactly
one module screen is visible.
"""

from __future__ import annotations

import pytest

from pentool.core.config import Config, set_config


@pytest.fixture(autouse=True)
def isolated_config(tmp_path):
    """Isolated configuration per test (same pattern as test_mouse_smoke.py)."""
    cfg = Config(
        db_path=str(tmp_path / "test.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19092,
    )
    set_config(cfg)
    return cfg


async def _wait_until(pilot, predicate, timeout: float = 8.0) -> bool:
    """Pause/render in small steps until predicate() is truthy or timeout."""
    waited = 0.0
    while waited < timeout:
        await pilot.pause(0.1)
        waited += 0.1
        if predicate():
            return True
    return predicate()


def _visible_module_screens(app) -> list[str]:
    """Ids of module screens currently shown (display is not False).

    Textual's query parser does not support CSS attribute selectors such as
    "[id^='screen-']", so iterate all widgets and filter by id prefix instead.
    """
    visible: list[str] = []
    for widget in app.query("*"):
        widget_id = widget.id or ""
        if not widget_id.startswith("screen-"):
            continue
        if getattr(widget, "display", True):
            visible.append(widget_id)
    return visible


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestScenarioS1FirstRun:
    @pytest.mark.asyncio
    async def test_launch_opens_only_the_dashboard(self) -> None:
        """S1 step 1: a fresh launch shows the Dashboard and nothing else."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app._exception is None
            assert app._active_module == "dashboard"
            assert _visible_module_screens(app) == ["screen-dashboard"]

    @pytest.mark.asyncio
    async def test_hotkey_opens_proxy_then_repeater_then_target(self) -> None:
        """S1 steps 5, 13, 29: P -> Proxy, R -> Repeater, T -> Target."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            # as if the project was created in step 4; module hotkeys are
            # gated on the project guard, which tests lift via this flag
            app._skip_project_guard = True

            await pilot.press("P")
            assert await _wait_until(pilot, lambda: app._active_module == "proxy"), "P did not open Proxy"
            assert await _wait_until(pilot, lambda: len(app.query("#proxy-subtabs")) > 0), "Proxy body not mounted"
            assert app._exception is None
            assert _visible_module_screens(app) == ["screen-proxy"]

            await pilot.press("R")
            assert await _wait_until(pilot, lambda: app._active_module == "repeater"), "R did not open Repeater"
            assert app._exception is None
            assert _visible_module_screens(app) == ["screen-repeater"]

            await pilot.press("T")
            assert await _wait_until(pilot, lambda: app._active_module == "target"), "T did not open Target"
            assert app._exception is None
            assert _visible_module_screens(app) == ["screen-target"]

            await pilot.press("P")
            assert await _wait_until(pilot, lambda: app._active_module == "proxy"), "P did not return to Proxy"
            assert app._exception is None
            assert _visible_module_screens(app) == ["screen-proxy"]

    @pytest.mark.asyncio
    async def test_new_project_hotkey_opens_file_selector_dialog(self) -> None:
        """S1 step 4: Ctrl+N opens the FileSelectorDialog (path is chosen next)."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.dialogs.file_selector import FileSelectorDialog

        app = PentoolApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+n")
            await pilot.pause(0.5)

            # FileSelectorDialog is a ModalScreen, so it lands on the screen
            # stack rather than in app.query's default scope.
            def _dialog_open() -> bool:
                return any(isinstance(s, FileSelectorDialog) for s in app.screen_stack)

            assert await _wait_until(pilot, _dialog_open, timeout=5.0), "Ctrl+N did not open FileSelectorDialog"
            assert app._exception is None
            assert _dialog_open()
