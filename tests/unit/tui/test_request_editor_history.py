"""Request editor: step back with a button, and the tab shows how many steps.

BUG-35 (owner request): the editor must be able to go back a few positions — a
button next to copy/paste — and the tab label should show a small number of steps
instead of the ``*`` "changed" marker. Textual's TextArea already keeps the undo
history; the panel exposes it and the Repeater draws the counter.
"""

from __future__ import annotations

import types

from pentool.tui.screens.repeater.screen import RepeaterScreen, _TabState
from pentool.tui.widgets.content_panel import ContentPanel


class _History:
    def __init__(self, steps: int = 0) -> None:
        self._undo_stack: list[int] = list(range(steps))
        self.cleared = False

    def clear(self) -> None:
        self._undo_stack.clear()
        self.cleared = True


class _Area:
    def __init__(self, steps: int = 0, text: str = "") -> None:
        self.history = _History(steps)
        self.text = text

    def undo(self) -> None:
        if self.history._undo_stack:
            self.history._undo_stack.pop()
            self.text = self.text[:-1]


class _Button:
    def __init__(self) -> None:
        self.label = "↶"
        self.tooltip = ""
        self.disabled = True


def _panel(area: _Area, monkeypatch, steps_icon: str = "↶"):  # noqa: ANN001, ANN202
    panel = object.__new__(ContentPanel)
    panel._buttons = ["undo", "copy", "paste"]
    button = _Button()
    monkeypatch.setattr(ContentPanel, "content_widget", property(lambda _self: area))
    monkeypatch.setattr(panel, "query_one", lambda selector, *_a: button if selector == "#cp-btn-undo" else button)
    panel.button_label = lambda _key: steps_icon  # type: ignore[method-assign]
    return panel, button


def test_undo_steps_reads_the_editor_history(monkeypatch) -> None:  # noqa: ANN001
    area = _Area(steps=2, text="GET / HTT")
    panel, _button = _panel(area, monkeypatch)

    assert panel.undo_steps() == 2
    assert panel.undo() is True
    assert panel.undo_steps() == 1
    assert area.text == "GET / HT"


def test_undo_with_empty_history_does_nothing(monkeypatch) -> None:  # noqa: ANN001
    area = _Area(steps=0, text="GET / HTTP/1.1")
    panel, _button = _panel(area, monkeypatch)

    assert panel.undo() is False
    assert area.text == "GET / HTTP/1.1"


def test_reset_history_clears_the_stack(monkeypatch) -> None:  # noqa: ANN001
    area = _Area(steps=3)
    panel, _button = _panel(area, monkeypatch)

    panel.reset_history()

    assert area.history.cleared is True
    assert panel.undo_steps() == 0


def test_undo_button_shows_the_step_count(monkeypatch) -> None:  # noqa: ANN001
    area = _Area(steps=3)
    panel, button = _panel(area, monkeypatch)

    panel.update_undo_label()

    assert button.label == "↶3"
    assert button.disabled is False
    assert "3 steps" in button.tooltip

    area.history._undo_stack.clear()
    panel.update_undo_label()

    assert button.label == "↶"
    assert button.disabled is True


def test_tab_label_shows_unsent_steps_and_resets_on_send(monkeypatch) -> None:  # noqa: ANN001
    screen = object.__new__(RepeaterScreen)
    state = _TabState("tab-1", "Tab")
    labels: list[str] = []
    panel = types.SimpleNamespace(update_tab_label=lambda _tab_id, label: labels.append(label))
    screen._tabs_panel = panel  # instance attribute, set in __init__
    monkeypatch.setattr(RepeaterScreen, "_undo_steps", lambda _self, _tab_id: 2)

    screen._update_tab_label(state)
    assert labels == ["Tab ·2"]

    # Same count again — no DOM write (a keystroke repaint per character was the
    # reason the label is compared first).
    screen._update_tab_label(state)
    assert labels == ["Tab ·2"]

    # After a successful Send the counter is relative to the sent state.
    state.steps_at_send = 2
    screen._update_tab_label(state)
    assert labels == ["Tab ·2", "Tab"]
