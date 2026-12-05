"""Divider behaviour: the drag marker, persisted split sizes, and minimum sizes.

Owner reports (2026-12-04):
  * the dash-dot line drawn while dragging a divider is mostly invisible — it was
    built as a 1x1 cell for horizontal dividers, so no line was ever drawn across
    the pair (and it had no layer, so panels could paint over it);
  * a split dragged by the user "collapses" back to its default when a lazy
    sub-tab body is rebuilt on tab switch;
  * at a short terminal a split is crushed until one panel is a single row.
"""

from __future__ import annotations

from textual import events
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.widgets import Static

from pentool.tui.widgets.resizable import ResizableColumn, ResizableRow
from pentool.tui.widgets.resize_handle import ResizeHandle


class _ColumnApp(App):
    """Stacked split — the divider is horizontal (the collapse/marker cases)."""

    CSS = "App { layers: overlay; }"

    def compose(self) -> ComposeResult:
        with ResizableColumn(min_child=3):
            with Vertical(id="top"):
                yield Static("top")
            with Vertical(id="bottom"):
                yield Static("bottom")


class _RowApp(App):
    """Side-by-side split — the divider is vertical."""

    CSS = "App { layers: overlay; }"

    def compose(self) -> ComposeResult:
        with ResizableRow(min_child=3):
            with Vertical(id="left"):
                yield Static("left")
            with Vertical(id="right"):
                yield Static("right")


def _down(handle: ResizeHandle) -> events.MouseDown:
    region = handle.region
    return events.MouseDown(
        handle,
        x=1,
        y=0,
        delta_x=0,
        delta_y=0,
        button=1,
        shift=False,
        meta=False,
        ctrl=False,
        screen_x=region.x + 1,
        screen_y=region.y,
        style=None,
    )


async def test_horizontal_divider_marker_spans_the_pair() -> None:
    app = _ColumnApp()
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        handle = app.query_one(ResizeHandle)
        pair = handle._row_region()

        handle.on_mouse_down(_down(handle))
        await pilot.pause()

        ghost = handle._ghost
        assert ghost is not None, "the drag marker is not mounted"
        assert ghost.size.width == pair.width, "the marker must span the whole pair"
        assert ghost.size.height == 1
        assert str(ghost.styles.layer) == "overlay", "panels must not paint over the marker"
        handle.on_mouse_up(
            events.MouseUp(
                handle,
                x=1,
                y=0,
                delta_x=0,
                delta_y=0,
                button=1,
                shift=False,
                meta=False,
                ctrl=False,
                screen_x=pair.x + 1,
                screen_y=pair.y,
                style=None,
            )
        )


async def test_vertical_divider_marker_spans_the_pair() -> None:
    app = _RowApp()
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        handle = app.query_one(ResizeHandle)
        pair = handle._row_region()

        handle.on_mouse_down(_down(handle))
        await pilot.pause()

        ghost = handle._ghost
        assert ghost is not None
        assert ghost.size.width == 1
        assert ghost.size.height == pair.height
        handle.on_mouse_up(
            events.MouseUp(
                handle,
                x=1,
                y=0,
                delta_x=0,
                delta_y=0,
                button=1,
                shift=False,
                meta=False,
                ctrl=False,
                screen_x=pair.x + 1,
                screen_y=pair.y,
                style=None,
            )
        )


async def test_user_split_survives_a_remount() -> None:
    """A lazy tab body remount must not reset the split the user dragged."""
    app = _ColumnApp()
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        wrapper = app.query_one(ResizableColumn)
        handle = wrapper.handles[0]

        handle._move_to(12)
        await pilot.pause()
        key = handle._weights_key()
        weights = app._split_weights.get(key)
        assert weights, "the dragged weights were not remembered"

        # what a sub-tab switch does: the body is dropped and rebuilt
        await wrapper.remove()
        await pilot.pause()
        rebuilt = ResizableColumn(
            Vertical(Static("top"), id="top"),
            Vertical(Static("bottom"), id="bottom"),
            min_child=3,
        )
        app.mount(rebuilt)
        await pilot.pause()
        await pilot.pause()

        restored_handle = rebuilt.handles[0]
        assert restored_handle._weights_key() == key
        assert restored_handle._last_weights == weights, "the split was reset to its default"


async def test_split_is_not_crushed_in_a_short_window() -> None:
    app = _ColumnApp()
    async with app.run_test(size=(60, 7)) as pilot:
        await pilot.pause()
        wrapper = app.query_one(ResizableColumn)

        assert wrapper.styles.min_height is not None
        assert int(wrapper.styles.min_height.value) == 2 * 3 + 1
        for panel in wrapper.panels:
            assert panel.size.height >= 3, "a panel was squeezed below min_child"
