"""QA regression (QA-BUG-9): Intruder's Start/Pause/Stop buttons must follow the tab state.

Owner-visible symptom: on Intruder the per-tab attack button always reads "▶ Start"
and "■ Stop" stays disabled, even while an attack is running or paused — the labels
are painted once when the tab body is built and never refreshed.

Real entry point: open Intruder with the `I` hotkey, then drive the documented
`action_toggle_pause()` / `action_stop()` actions (the ones bound in
`hotkey/defaults._INTRUDER_ENTRIES`) and read the real `#btn-tab-start-<tab_id>` /
`#btn-tab-stop-<tab_id>` widgets. The tab state (`tab.running` / `tab.paused`) is the
same object the production code reads; only `tab.attack` is a stand-in because the
network client is the boundary the plan says to mock.
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp

try:
    from pentool.tui.screens.intruder.screen import IntruderScreen
except ModuleNotFoundError:  # pragma: no cover - core CI only
    pytest.skip("Intruder screen unavailable", allow_module_level=True)


class _FakeAttack:
    """An attack with nothing to do: pause/resume/stop must exist and return."""

    async def pause(self) -> None: ...

    async def resume(self) -> None: ...

    async def stop(self) -> None: ...


async def _open_intruder(pilot) -> IntruderScreen:
    await pilot.pause()
    await pilot.press("I")
    for _ in range(60):
        await pilot.pause()
        hits = pilot.app.query(IntruderScreen)
        if hits and hits.first()._active_tab is not None:
            return hits.first()
    raise AssertionError("Intruder screen did not mount with an active tab")


def _buttons(screen: IntruderScreen):
    from pentool.tui.widgets.toolbar_button import ToolbarButton

    tab_id = screen._active_tab.tab_id
    start = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)
    stop = screen.query_one(f"#btn-tab-stop-{tab_id}", ToolbarButton)
    return tab_id, start, stop


def _start_fake_attack(screen: IntruderScreen) -> None:
    tab = screen._active_tab
    assert tab is not None, "the screen has no active tab to run an attack on"
    tab.attack = _FakeAttack()
    tab.running = True
    tab.paused = False
    # The user-visible refresh the screen runs on a state change.
    screen._refresh_actions()


@pytest.mark.asyncio
async def test_fresh_tab_shows_start() -> None:
    """Before any attack the button must offer Start and Stop must be disabled."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _open_intruder(pilot)
        _, start, stop = _buttons(screen)
        assert start.label == "▶ Start"
        assert stop.disabled is True, "Stop must be disabled before an attack runs"


@pytest.mark.asyncio
async def test_running_attack_label_is_pause() -> None:
    """While an attack runs the button says Pause and Stop is enabled."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _open_intruder(pilot)
        _start_fake_attack(screen)
        _, start, stop = _buttons(screen)
        assert start.label == "▮▮ Pause", f"running attack still shows {start.label!r}"
        assert stop.disabled is False, "Stop is disabled while an attack is running"


@pytest.mark.asyncio
async def test_pause_resume_toggles_the_label() -> None:
    """action_toggle_pause() flips Pause ↔ Resume on the real button."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _open_intruder(pilot)
        _start_fake_attack(screen)
        _, start, _ = _buttons(screen)

        screen.action_toggle_pause()
        await pilot.pause()
        tab = screen._active_tab
        assert tab is not None and tab.paused is True
        assert start.label == "▶▶ Resume", f"paused attack shows {start.label!r}"

        screen.action_toggle_pause()
        await pilot.pause()
        assert tab.paused is False
        assert start.label == "▮▮ Pause", f"resumed attack shows {start.label!r}"


@pytest.mark.asyncio
async def test_stop_resets_to_start_even_when_paused() -> None:
    """Stopping a paused attack resets the button to Start, Stop disabled."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _open_intruder(pilot)
        _start_fake_attack(screen)
        _, start, stop = _buttons(screen)

        screen.action_toggle_pause()
        await pilot.pause()
        assert start.label == "▶▶ Resume"

        screen.action_stop()
        await pilot.pause()
        tab = screen._active_tab
        assert tab is not None
        assert tab.running is False
        assert start.label == "▶ Start", f"stopped attack shows {start.label!r}"
        assert stop.disabled is True
