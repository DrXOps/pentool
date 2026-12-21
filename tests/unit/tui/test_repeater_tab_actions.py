"""Repeater: per-request actions live in the tab, the module strip keeps the tab pair.

Owner rule (BUG-22): what acts on one request belongs to that request's toolbar; what
concerns the module stays in the module strip; the header shows state. Send / Cancel /
Follow / "send to another module" therefore moved into the tab's own row.
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp
from pentool.tui.screens.repeater.screen import RepeaterScreen
from pentool.tui.widgets.toolbar_button import ToolbarButton

EXPECTED_ACTIONS = {"send", "cancel", "follow", "decoder", "comparer", "intruder"}


@pytest.fixture(autouse=True)
def _no_project_history(monkeypatch):
    """A fresh screen: no tabs from this machine's project DB."""
    monkeypatch.setattr(RepeaterScreen, "_get_db_path", lambda _self: "")


async def _open_repeater(pilot) -> RepeaterScreen:
    await pilot.pause()
    pilot.app.action_switch_module("repeater")
    for _ in range(120):
        await pilot.pause()
        screen = pilot.app.module_screen("repeater")
        if screen is not None and getattr(screen, "_active_tab_id", None):
            return screen
    raise AssertionError("RepeaterScreen did not mount with an active tab")


def test_the_module_strip_keeps_only_the_tab_pair() -> None:
    """Send/Follow are per-request — they must not be back in the module header."""
    screen = object.__new__(RepeaterScreen)
    screen._follow_redirects = True
    screen._sending = False

    actions = [action.action for action in screen.header_spec().actions]

    assert actions == ["new_tab", "close_tab"], actions


async def test_the_tab_body_carries_the_six_actions() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 44)) as pilot:
        screen = await _open_repeater(pilot)
        tab_id = screen._active_tab_id

        row = screen.query_one(f"#tab-actions-{tab_id}")
        buttons = list(row.query(ToolbarButton))
        verbs = {button.data_action for button in buttons}

        assert verbs == EXPECTED_ACTIONS, f"в строке вкладки не те действия: {verbs}"
        assert all(button.id and button.id.startswith("rep-act-") for button in buttons)


async def test_follow_toggles_on_the_tab_not_in_the_header() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 44)) as pilot:
        screen = await _open_repeater(pilot)
        tab_id = screen._active_tab_id
        follow = screen.query_one(f"#rep-act-follow-{tab_id}", ToolbarButton)
        before = screen._follow_redirects

        await pilot.click(follow)
        await pilot.pause()

        assert screen._follow_redirects is not before, "флаг Follow не переключился"
        expected = "ON" if screen._follow_redirects else "OFF"
        assert expected in follow.label, f"подпись кнопки не обновилась: {follow.label}"


async def test_send_state_flips_between_send_and_cancel(monkeypatch) -> None:
    """`_sending` drives both buttons; the header no longer shows it."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 44)) as pilot:
        screen = await _open_repeater(pilot)
        tab_id = screen._active_tab_id
        send = screen.query_one(f"#rep-act-send-{tab_id}", ToolbarButton)
        cancel = screen.query_one(f"#rep-act-cancel-{tab_id}", ToolbarButton)

        assert not send.disabled and cancel.disabled

        screen._sending = True
        screen._refresh_tab_actions()
        await pilot.pause()

        assert send.disabled, "Send остался доступен во время отправки"
        assert not cancel.disabled, "Cancel не включился во время отправки"
