"""E2E: IntruderScreen — the Start/Pause/Stop button tells the truth about state.

The attack controls live in the **tab's** action box (owner rule 2026-12-01: what acts
on one tab sits with that tab), not in the module strip. Their ids are
``#btn-tab-start-<tab_id>`` / ``#btn-tab-stop-<tab_id>`` (``_TabId.BTN_TAB_START`` /
``BTN_TAB_STOP``), and the labels are rewritten by ``_refresh_tab_actions()`` from
``_IntruderTabState.running`` / ``.paused``.

The state these labels mirror lives on the active tab (``tab.running`` / ``tab.paused``),
not on the screen: when Intruder became multi-tab, per-tab attack state moved into the
tab. These tests drive the documented actions (``action_toggle_pause`` /
``action_stop``) and read the real per-tab buttons.

NOTE (QA-BUG-9, fixed 2026-12-19): these tests guard the fix. The active tab id is
no longer a screen attribute that nobody assigned — it is read from the tab panel
(`IntruderScreen._active_tab_id` -> `TabbedContentPanel.active_tab_id`), and
`refresh_header()` — the call every attack transition makes — now also repaints the
tab's action box.
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp
from pentool.tui.screens.intruder.screen import IntruderScreen
from pentool.tui.widgets.toolbar_button import ToolbarButton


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


def _start_control(screen: IntruderScreen) -> ToolbarButton:
    tab = screen._active_tab
    assert tab is not None, "the screen has no active tab to run an attack on"
    return screen.query_one(f"#btn-tab-start-{tab.tab_id}", ToolbarButton)


def _stop_control(screen: IntruderScreen) -> ToolbarButton:
    tab = screen._active_tab
    assert tab is not None
    return screen.query_one(f"#btn-tab-stop-{tab.tab_id}", ToolbarButton)


def _start_fake_attack(screen: IntruderScreen) -> None:
    """Put the active tab into "attack running" without touching the network."""
    tab = screen._active_tab
    assert tab is not None, "the screen has no active tab to run an attack on"
    tab.attack = _FakeAttack()
    tab.running = True
    tab.paused = False
    screen.refresh_header()  # what the app calls after a state change


@pytest.mark.e2e
class TestIntruderScreen:
    async def test_fresh_tab_starts_stopped(self) -> None:
        """A fresh tab must offer Start, and Stop must be disabled."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_intruder(pilot)
            assert _start_control(screen).label == "▶ Start"
            assert _stop_control(screen).disabled is True, "Stop must not be clickable before an attack"

    async def test_pause_resume_button_label_toggles(self) -> None:
        """Pause → "▶▶ Resume", resume → "▮▮ Pause", both reflected on the tab."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_intruder(pilot)
            _start_fake_attack(screen)
            tab = screen._active_tab
            start = _start_control(screen)

            assert start.label == "▮▮ Pause", f"running attack shows {start.label!r}"

            screen.action_toggle_pause()
            await pilot.pause()
            assert tab is not None and tab.paused is True
            assert start.label == "▶▶ Resume", f"paused attack shows {start.label!r}"

            screen.action_toggle_pause()
            await pilot.pause()
            assert tab.paused is False
            assert start.label == "▮▮ Pause", f"resumed attack shows {start.label!r}"

    async def test_stop_resets_pause_label_even_when_paused(self) -> None:
        """Stopping while paused resets to "▶ Start" and disables Stop."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_intruder(pilot)
            _start_fake_attack(screen)
            tab = screen._active_tab
            start = _start_control(screen)
            stop = _stop_control(screen)

            screen.action_toggle_pause()
            await pilot.pause()
            assert start.label == "▶▶ Resume"

            screen.action_stop()
            await pilot.pause()
            assert tab is not None
            assert tab.running is False
            assert tab.paused is False
            assert start.label == "▶ Start", f"stopped attack shows {start.label!r}"
            assert stop.disabled is True

    async def test_switching_tabs_repaints_the_action_box(self) -> None:
        """Each tab's buttons follow that tab's state — a running tab does not leak.

        The action box is per tab (`#btn-tab-start-<tab_id>`), and the id it is
        painted for must be the tab the user is looking at: switching to an idle
        tab must show Start/disabled Stop, switching back must show the running
        tab's Pause/enabled Stop.
        """
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_intruder(pilot)
            panel = screen._tc_panel
            running_id = panel.active_tab_id
            assert running_id is not None
            _start_fake_attack(screen)

            idle_id = panel.action_new_tab()
            for _ in range(60):
                await pilot.pause()
                if panel.active_tab_id == idle_id and screen.query(f"#btn-tab-start-{idle_id}"):
                    break
            assert panel.active_tab_id == idle_id

            idle_start = screen.query_one(f"#btn-tab-start-{idle_id}", ToolbarButton)
            idle_stop = screen.query_one(f"#btn-tab-stop-{idle_id}", ToolbarButton)
            assert idle_start.label == "▶ Start", f"idle tab shows {idle_start.label!r}"
            assert idle_stop.disabled is True

            panel.switch_to(running_id)
            for _ in range(60):
                await pilot.pause()
                if panel.active_tab_id == running_id:
                    break
            running_start = screen.query_one(f"#btn-tab-start-{running_id}", ToolbarButton)
            running_stop = screen.query_one(f"#btn-tab-stop-{running_id}", ToolbarButton)
            assert running_start.label == "▮▮ Pause", f"running tab shows {running_start.label!r}"
            assert running_stop.disabled is False
