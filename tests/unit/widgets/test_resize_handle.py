"""ResizeHandle: full-length line, `fr` sizes, quiet drag, keyboard nudges.

The old tests pinned the old contract (a single "│", immediate resize on every mouse move,
absolute cells). These pin the new one, ported back from the TESTTUI experiment:

* the line covers the whole divider (that was the "the line is cut off" bug);
* a quiet drag repaints only the line and applies panels on mouse-up;
* sizes become `fr` equal to cells, so a window resize keeps the proportions.
"""

from __future__ import annotations

import types
from unittest.mock import MagicMock, patch

from textual.css.scalar import Unit
from textual.events import MouseDown, MouseMove, MouseUp

from pentool.tui.widgets.resize_handle import ResizeHandle


def _mouse_down(sx: int = 30, sy: int = 30, button: int = 1) -> MagicMock:
    ev = MagicMock(spec=MouseDown)
    ev.button = button
    ev.screen_x, ev.screen_y = sx, sy
    ev.stop = MagicMock()
    return ev


def _mouse_move(sx: int = 30, sy: int = 30) -> MagicMock:
    ev = MagicMock(spec=MouseMove)
    ev.screen_x, ev.screen_y = sx, sy
    ev.stop = MagicMock()
    return ev


def _mouse_up() -> MagicMock:
    ev = MagicMock(spec=MouseUp)
    ev.stop = MagicMock()
    return ev


def _panel(size: int = 20) -> MagicMock:
    panel = MagicMock()
    panel.is_mounted = True
    panel.outer_size = types.SimpleNamespace(width=size, height=size)
    panel.styles = MagicMock()
    return panel


def _handle(vertical: bool = False, fraction: bool = True, live: bool = False) -> ResizeHandle:
    with patch("textual.widget.Widget.__init__", return_value=None):
        h = ResizeHandle.__new__(ResizeHandle)
    h._classes = set()
    h.styles = MagicMock()
    h._left_ref = "left-panel"
    h._right_ref = "right-panel"
    h._vertical = vertical
    h._min_left = 8
    h._min_right = 8
    h._fraction = fraction
    h._live = live
    h._use_fraction = fraction
    h._dragging = False
    h._start_pointer = 0
    h._start_left = 0
    h._pair_total = 0
    h._target_left = 0
    # The tooltip property is a data descriptor that touches the screen; the bare object has
    # none, so set its backing field directly.
    h._tooltip = "Drag to resize"
    h._saved_tooltip = "Drag to resize"
    h.add_class = MagicMock()
    h.remove_class = MagicMock()
    h.refresh = MagicMock()
    h.capture_mouse = MagicMock()
    h.release_mouse = MagicMock()
    h.post_message = MagicMock()
    return h


def _with_panels(h: ResizeHandle, left: MagicMock, right: MagicMock) -> None:
    """A row of two `fr` panels plus the id lookup the handle does."""
    host = MagicMock()
    host.query_one = lambda selector, cls=None: {
        "#left-panel": left,
        "#right-panel": right,
    }[selector]
    for panel in (left, right):
        panel.styles.width = types.SimpleNamespace(unit=Unit.FRACTION, value=1.0)
    parent = MagicMock()
    parent.children = [left, right]
    parent.region = types.SimpleNamespace(x=0, y=0, width=80, height=20)
    # The handle clamps the pair to the parent's own space, not to the pair's outer sizes.
    parent.size = types.SimpleNamespace(width=40, height=40)
    patchers = [
        patch.object(ResizeHandle, "screen", new=property(lambda _self: host)),
        patch.object(ResizeHandle, "parent", new=property(lambda _self: parent)),
    ]
    for patcher in patchers:
        patcher.start()
    h._panel_patchers = patchers  # type: ignore[attr-defined]


class TestRendering:
    def test_side_by_side_line_covers_the_whole_height(self) -> None:
        h = _handle()
        with patch.object(ResizeHandle, "size", new=types.SimpleNamespace(width=1, height=12)):
            rendered = h.render()

        assert rendered.splitlines() == ["│"] * 12, "the line must run along the whole panel height"

    def test_stacked_line_covers_the_whole_width(self) -> None:
        h = _handle(vertical=True)
        with patch.object(ResizeHandle, "size", new=types.SimpleNamespace(width=7, height=1)):
            rendered = h.render()

        assert rendered == "─" * 7

    def test_quiet_drag_draws_a_dash_dot_line_without_digits(self) -> None:
        h = _handle(live=False)
        h._dragging = True
        with patch.object(ResizeHandle, "size", new=types.SimpleNamespace(width=1, height=6)):
            rendered = h.render()

        assert rendered.splitlines() == ["┊"] * 6, "во время тяги линия штрихпунктирная"
        assert not any(char.isdigit() for char in rendered), "цифры на линии не нужны"

    def test_dash_dot_marker_follows_the_pointer(self) -> None:
        h = _handle()
        h._target_left = 30
        ghost = MagicMock()
        ghost.styles = MagicMock()
        h._ghost = ghost
        region = types.SimpleNamespace(x=10, y=5, width=80, height=20)
        with patch.object(ResizeHandle, "parent", new=property(lambda _self: types.SimpleNamespace(region=region))):
            h._move_ghost(screen_x=42, screen_y=9)

        assert ghost.styles.offset == (42, 5), "маркер должен стоять под курсором, в границах ряда"

    def test_drag_mounts_and_drops_the_marker(self) -> None:
        h = _handle(live=False)
        h._mount_ghost = MagicMock()
        h._move_ghost = MagicMock()
        h._drop_ghost = MagicMock()
        left, right = _panel(20), _panel(20)
        _with_panels(h, left, right)
        try:
            h.on_mouse_down(_mouse_down(sx=30))
            h.on_mouse_move(_mouse_move(sx=40))
            h.on_mouse_up(_mouse_up())
        finally:
            for p in h._panel_patchers:  # type: ignore[attr-defined]
                p.stop()

        h._mount_ghost.assert_called_once()
        h._move_ghost.assert_called_with(40, 30)
        h._drop_ghost.assert_called_once()


class TestMouse:
    def test_quiet_drag_does_not_resize_panels_until_release(self) -> None:
        h = _handle(live=False)
        left, right = _panel(20), _panel(20)
        _with_panels(h, left, right)
        try:
            h.on_mouse_down(_mouse_down(sx=30))
            after_down = (left.styles.width, right.styles.width)
            h.on_mouse_move(_mouse_move(sx=40))
        finally:
            for p in h._panel_patchers:  # type: ignore[attr-defined]
                p.stop()

        assert h.dragging is True
        assert h._target_left == 30, "a quiet drag changes the target only, not the panels"
        assert (left.styles.width, right.styles.width) == after_down

    def test_release_applies_the_previewed_size(self) -> None:
        h = _handle(live=False)
        left, right = _panel(20), _panel(20)
        _with_panels(h, left, right)
        try:
            h.on_mouse_down(_mouse_down(sx=30))
            h.on_mouse_move(_mouse_move(sx=35))
            h.on_mouse_up(_mouse_up())
        finally:
            for p in h._panel_patchers:  # type: ignore[attr-defined]
                p.stop()

        assert h.dragging is False
        assert left.styles.width == "25fr"
        assert right.styles.width == "15fr"

    def test_live_drag_resizes_immediately(self) -> None:
        h = _handle(live=True)
        left, right = _panel(20), _panel(20)
        _with_panels(h, left, right)
        try:
            h.on_mouse_down(_mouse_down(sx=30))
            h.on_mouse_move(_mouse_move(sx=35))
        finally:
            for p in h._panel_patchers:  # type: ignore[attr-defined]
                p.stop()

        assert left.styles.width == "25fr"

    def test_a_non_left_button_is_ignored(self) -> None:
        h = _handle()

        h.on_mouse_down(_mouse_down(button=3))

        assert h.dragging is False


class TestFixedPartners:
    def test_a_one_row_pane_refuses_the_gesture(self) -> None:
        """A log/status line next to a panel is not a resize partner (the collapse bug)."""
        h = _handle(vertical=True)
        left, right = _panel(30), _panel(1)
        _with_panels(h, left, right)
        try:
            h.on_mouse_down(_mouse_down(sy=10))
        finally:
            for patcher in h._panel_patchers:  # type: ignore[attr-defined]
                patcher.stop()

        assert h.dragging is False


class TestKeyboard:
    def test_nudge_moves_the_divider(self) -> None:
        h = _handle()
        left, right = _panel(20), _panel(20)
        _with_panels(h, left, right)
        try:
            h.action_nudge(5)
        finally:
            for p in h._panel_patchers:  # type: ignore[attr-defined]
                p.stop()

        assert left.styles.width == "25fr"

    def test_nudge_respects_the_minimum(self) -> None:
        h = _handle()
        left, right = _panel(20), _panel(20)
        _with_panels(h, left, right)
        try:
            h.action_nudge(-100)
        finally:
            for p in h._panel_patchers:  # type: ignore[attr-defined]
                p.stop()

        assert left.styles.width == "8fr", "the left panel must not shrink below min_left"
        assert right.styles.width == "32fr"

    def test_handle_is_focusable_and_does_select_text(self) -> None:
        assert ResizeHandle.can_focus is True
        assert ResizeHandle.ALLOW_SELECT is False
        keys = {binding.key for binding in ResizeHandle.BINDINGS}
        assert {"left", "right", "shift+left", "shift+right"} <= keys


class TestFraction:
    def test_adopt_row_converts_only_the_divider_pair(self) -> None:
        h = _handle()
        left, right = _panel(20), _panel(20)
        log_row, _ = _panel(1), None
        _with_panels(h, left, right)
        try:
            h._panel_patchers[1].stop()  # type: ignore[attr-defined]
            parent = MagicMock()
            parent.children = [left, right, log_row]
            with patch.object(ResizeHandle, "parent", new=property(lambda _self: parent)):
                h._adopt_row()
        finally:
            for patcher in h._panel_patchers:  # type: ignore[attr-defined]
                patcher.stop()

        assert left.styles.width == "20fr"
        assert right.styles.width == "20fr"
        assert not isinstance(log_row.styles.height, str), (
            "фиксированная строка лога не должна становиться fr — иначе всё схлопывается"
        )

    def test_absolute_rows_become_proportional(self) -> None:
        """Cells → fr on the first drag: otherwise a window resize clips the layout."""
        h = _handle()
        left, right = _panel(20), _panel(20)
        _with_panels(h, left, right)
        for panel in (left, right):
            panel.styles.width = types.SimpleNamespace(unit=Unit.CELLS, value=20)
        try:
            h._adopt_row()
        finally:
            for patcher in h._panel_patchers:  # type: ignore[attr-defined]
                patcher.stop()

        assert h._use_fraction is True
        assert left.styles.width == "20fr"
        assert right.styles.width == "20fr"
