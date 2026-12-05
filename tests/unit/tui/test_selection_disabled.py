"""Screen-level text selection is off: dragging a button/table must not select text.

Textual 8 defaults `Widget.ALLOW_SELECT` to True, and `Screen._forward_event`
arms a selection on *every* MouseDown whose widget allows it. With tables,
buttons and cards all allowing it, a click-drag anywhere (or a lost MouseUp)
kept a highlight following the pointer — the owner saw text selected without
ever entering a text field.

Selection inside `TextArea` is a separate, widget-internal mechanism and stays.
"""

from __future__ import annotations

from pentool.tui.app import PentoolApp


def test_app_disables_screen_level_selection() -> None:
    assert PentoolApp.ALLOW_SELECT is False


def test_resize_handle_disables_selection() -> None:
    """Dragging a divider must not select the panels' text either."""
    from pentool.tui.widgets.resize_handle import ResizeHandle

    assert ResizeHandle.ALLOW_SELECT is False
