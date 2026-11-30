"""Target: "Use AI" is a header toggle in the same row as Scope/Crawl/Export.

It used to be a checkbox in its own config row, which ate a full band of the terminal. The
owner asked for it to sit with the other buttons; with AI off the action stays visible and is
disabled (the same rule as every other AI gate).
"""

from __future__ import annotations

import types

from pentool.tui.screens.target.screen import TargetScreen


def _screen(monkeypatch, *, ai_on: bool) -> TargetScreen:
    screen = object.__new__(TargetScreen)
    screen._use_ai = False
    screen.refresh_header = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr("pentool.core.config.get_config", lambda: types.SimpleNamespace(ai_enabled=ai_on))
    return screen


def _ai_action(screen: TargetScreen):
    actions = screen.header_spec().actions
    return next(action for action in actions if action.action == "ai")


def test_the_toggle_sits_with_the_other_header_buttons(monkeypatch) -> None:
    screen = _screen(monkeypatch, ai_on=True)

    action_ids = [action.action for action in screen.header_spec().actions]

    assert "ai" in action_ids
    assert {"add_scope", "crawl_scope", "export"} <= set(action_ids)


def test_ai_on_toggles_the_flag_and_the_label(monkeypatch) -> None:
    screen = _screen(monkeypatch, ai_on=True)
    assert "OFF" in _ai_action(screen).label

    screen.header_action("ai")

    assert screen._use_ai is True
    assert "ON" in _ai_action(screen).label


def test_ai_off_disables_the_action_and_ignores_the_click(monkeypatch) -> None:
    screen = _screen(monkeypatch, ai_on=False)

    action = _ai_action(screen)
    screen.header_action("ai")

    assert action.enabled is False
    assert screen._use_ai is False


def test_ai_mode_off_clamps_a_previously_enabled_toggle(monkeypatch) -> None:
    screen = _screen(monkeypatch, ai_on=False)
    screen._use_ai = True

    screen._sync_ai_ui()

    assert screen._use_ai is False
