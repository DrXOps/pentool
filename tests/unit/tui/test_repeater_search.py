"""Ctrl+F search in the Repeater: the field opens inside the block with the cursor.

BUG-33: `ctrl+f` is an App-level binding whose action lived only on the Repeater
screen — no forwarder, so the key did nothing. The owner then clarified the field has
to appear INSIDE the request or response block (not in a row under the Send buttons),
so every panel owns a search bar docked at its bottom edge and Ctrl+F opens the one
for the focused panel.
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


def _screen_with_bars(bars: dict[str, _Bar], monkeypatch) -> RepeaterScreen:  # noqa: ANN001
    screen = object.__new__(RepeaterScreen)
    monkeypatch.setattr(RepeaterScreen, "_active_tab_id", property(lambda _self: "tab-1"))
    screen._search_query = ""
    screen._search_regex = False
    screen._search_target = "request"
    screen._search_matches = []
    screen._search_current = 0
    screen._search_last_query = ""

    def bar_for(_self, side: str) -> _Bar:
        return bars[side]

    def visible(_self) -> _Bar:
        for side in ("request", "response"):
            if bars[side].display:
                return bars[side]
        return bars["request"]

    monkeypatch.setattr(RepeaterScreen, "_search_bar_for", bar_for)
    monkeypatch.setattr(RepeaterScreen, "_search_bar", property(visible))
    return screen


def test_ctrl_f_opens_the_bar_inside_the_focused_panel(monkeypatch) -> None:  # noqa: ANN001
    bars = {"request": _Bar(), "response": _Bar()}
    screen = _screen_with_bars(bars, monkeypatch)
    monkeypatch.setattr(screen, "_search_target_for_focus", lambda: "response", raising=False)

    screen.action_toggle_search()

    assert bars["response"].shown == 1, "the field appears in the response block"
    assert bars["response"].targets == ["response"]
    assert bars["request"].display is False

    screen.action_toggle_search()
    assert bars["response"].display is False, "the same key closes it"


def test_opening_the_other_side_hides_the_first_bar(monkeypatch) -> None:  # noqa: ANN001
    bars = {"request": _Bar(), "response": _Bar()}
    screen = _screen_with_bars(bars, monkeypatch)
    monkeypatch.setattr(screen, "_search_target_for_focus", lambda: "request", raising=False)
    screen.action_toggle_search()
    assert bars["request"].display is True

    monkeypatch.setattr(screen, "_search_target_for_focus", lambda: "response", raising=False)
    screen.action_toggle_search()

    assert bars["request"].display is False, "only one field is open at a time"
    assert bars["response"].display is True


def test_ctrl_f_without_focus_keeps_the_last_target(monkeypatch) -> None:  # noqa: ANN001
    bars = {"request": _Bar(), "response": _Bar()}
    screen = _screen_with_bars(bars, monkeypatch)
    screen._search_target = "request"
    monkeypatch.setattr(screen, "_search_target_for_focus", lambda: None, raising=False)

    screen.action_toggle_search()

    assert bars["request"].targets == ["request"]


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
    bars = {"request": _Bar(), "response": _Bar()}
    screen = _screen_with_bars(bars, monkeypatch)
    jumps: list[int] = []
    monkeypatch.setattr(screen, "_get_active_text", lambda: "abc X abc", raising=False)
    monkeypatch.setattr(screen, "_jump_to_match", lambda _t, off: jumps.append(off), raising=False)
    screen._search_query = "abc"

    screen._run_search(1)
    assert jumps == [0], "Enter must land on the first match, not the second"
    assert bars["request"].counts[-1] == (1, 2)

    screen._run_search(1)
    assert jumps == [0, 6]
    assert bars["request"].counts[-1] == (2, 2)

    screen._run_search(1)
    assert jumps == [0, 6, 0], "past the last match it wraps"

    screen._search_query = "X"
    screen._run_search(1)
    assert jumps[-1] == 4, "a new query starts from its own first match"


def test_escape_clears_matches(monkeypatch) -> None:  # noqa: ANN001
    bars = {"request": _Bar(), "response": _Bar()}
    screen = _screen_with_bars(bars, monkeypatch)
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
