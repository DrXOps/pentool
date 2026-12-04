"""Ctrl+F search in the Repeater: the field opens in the panel with the cursor.

BUG-33: `ctrl+f` is an App-level binding whose action lived only on the Repeater
screen — no forwarder, so the key did nothing; and the search followed a global
Req/Resp toggle instead of the panel the user was reading.
"""

from __future__ import annotations

import types

from pentool.tui.app import PentoolApp
from pentool.tui.screens.repeater.screen import RepeaterScreen
from pentool.tui.widgets.search_bar import SearchBar


class _Bar:
    def __init__(self) -> None:
        self.display = False
        self.counts: list[tuple[int, int]] = []
        self.targets: list[str] = []
        self.shown = 0

    def show(self) -> None:
        self.display = True
        self.shown += 1

    def hide(self) -> None:
        self.display = False

    def set_target(self, target: str) -> None:
        self.targets.append(target)

    def set_count(self, current: int, total: int) -> None:
        self.counts.append((current, total))


def _screen_with_bar(bar: _Bar, monkeypatch) -> RepeaterScreen:  # noqa: ANN001
    screen = object.__new__(RepeaterScreen)
    monkeypatch.setattr(RepeaterScreen, "_active_tab_id", property(lambda _self: "tab-1"))
    screen._search_query = ""
    screen._search_regex = False
    screen._search_target = "request"
    screen._search_matches = []
    screen._search_current = 0
    screen._search_last_query = ""
    monkeypatch.setattr(RepeaterScreen, "_search_bar", property(lambda _self: bar))
    return screen


def test_ctrl_f_opens_the_bar_for_the_panel_under_the_cursor(monkeypatch) -> None:  # noqa: ANN001
    bar = _Bar()
    screen = _screen_with_bar(bar, monkeypatch)
    monkeypatch.setattr(screen, "_search_target_for_focus", lambda: "response", raising=False)

    screen.action_toggle_search()

    assert bar.shown == 1
    assert bar.targets == ["response"], "the search must point at the panel the cursor is in"
    assert bar.display is True

    screen.action_toggle_search()
    assert bar.display is False, "the same key closes it"


def test_ctrl_f_without_focus_keeps_the_last_target(monkeypatch) -> None:  # noqa: ANN001
    bar = _Bar()
    screen = _screen_with_bar(bar, monkeypatch)
    screen._search_target = "request"
    monkeypatch.setattr(screen, "_search_target_for_focus", lambda: None, raising=False)

    screen.action_toggle_search()

    assert bar.targets == ["request"]


def test_focus_resolves_to_the_editor_or_the_viewer(monkeypatch) -> None:  # noqa: ANN001
    screen = object.__new__(RepeaterScreen)
    monkeypatch.setattr(RepeaterScreen, "_active_tab_id", property(lambda _self: "tab-1"))

    class _Node:
        def __init__(self, parent=None) -> None:  # noqa: ANN001
            self.parent = parent

    editor = _Node()
    leaf = _Node(parent=editor)  # e.g. the TextArea inside the editor panel
    monkeypatch.setattr(RepeaterScreen, "screen", property(lambda _self: types.SimpleNamespace(focused=leaf)))
    monkeypatch.setattr(screen, "_editor", lambda _tab: editor, raising=False)
    monkeypatch.setattr(screen, "_viewer", lambda _tab: _Node(), raising=False)

    assert screen._search_target_for_focus() == "request"


def test_run_search_starts_at_the_first_match_and_wraps(monkeypatch) -> None:  # noqa: ANN001
    bar = _Bar()
    screen = _screen_with_bar(bar, monkeypatch)
    jumps: list[int] = []
    monkeypatch.setattr(screen, "_get_active_text", lambda: "abc X abc", raising=False)
    monkeypatch.setattr(screen, "_jump_to_match", lambda _t, off: jumps.append(off), raising=False)
    screen._search_query = "abc"

    screen._run_search(1)
    assert jumps == [0], "Enter must land on the first match, not the second"
    assert bar.counts[-1] == (1, 2)

    screen._run_search(1)
    assert jumps == [0, 6]
    assert bar.counts[-1] == (2, 2)

    screen._run_search(1)
    assert jumps == [0, 6, 0], "past the last match it wraps"

    screen._search_query = "X"
    screen._run_search(1)
    assert jumps[-1] == 4, "a new query starts from its own first match"


def test_escape_clears_matches(monkeypatch) -> None:  # noqa: ANN001
    bar = _Bar()
    screen = _screen_with_bar(bar, monkeypatch)
    screen._search_matches = [0, 4]
    screen._search_current = 1
    focused: list[bool] = []
    monkeypatch.setattr(screen, "call_after_refresh", lambda cb: focused.append(True), raising=False)
    monkeypatch.setattr(screen, "_focus_search_panel", lambda: None, raising=False)

    screen.on_search_bar_closed(SearchBar.Closed())

    assert screen._search_matches == []
    assert focused == [True], "Esc gives the cursor back to the searched panel"


def test_app_forwards_toggle_search_to_the_focused_widget_chain(monkeypatch) -> None:  # noqa: ANN001
    calls: list[str] = []

    class _ScreenLike:
        def action_toggle_search(self) -> None:
            calls.append("search")

        def action_toggle_diff(self) -> None:
            calls.append("diff")

    leaf = types.SimpleNamespace(parent=_ScreenLike())
    monkeypatch.setattr(PentoolApp, "focused", property(lambda _self: leaf))

    app = object.__new__(PentoolApp)
    app.action_toggle_search()
    app.action_toggle_diff()

    assert calls == ["search", "diff"]
