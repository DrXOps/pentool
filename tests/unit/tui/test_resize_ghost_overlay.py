"""The drag marker is painted above the panels it previews.

The marker is a `Static` mounted on the Screen with `position: absolute` and an offset. Its CSS
used to sit in `ResizeHandle.DEFAULT_CSS`, which only applies to the handle and its
descendants — a Screen-mounted Static never saw the rule, so the marker landed at the bottom of
the screen instead of under the pointer. The rule lives in `app.tcss` now, and the marker's
size/position are also set programmatically.

This test hit-tests the screen at the marker's corner: if anything other than the marker is on
top there, the preview is invisible (painted over by a panel).
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp
from pentool.tui.widgets.resize_handle import ResizeHandle


@pytest.mark.asyncio
async def test_the_marker_is_the_topmost_widget_under_the_pointer() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        for _ in range(10):
            await pilot.pause()
        app.action_switch_module("target")
        for _ in range(30):
            await pilot.pause()

        handle = app.query_one(ResizeHandle)
        handle._dragging = True
        handle._mount_ghost(handle.region.x + 2, handle.region.y + 1)
        for _ in range(5):
            await pilot.pause()

        ghost = app.query_one(".resize-ghost")
        corner = (ghost.region.x, ghost.region.y)
        under = app.screen.get_widget_at(*corner)

        assert "resize-ghost" in under[0].classes, "маркер перекрыт панелью — пользователь не увидит будущее положение"
        assert ghost.region.height > 1, "маркер должен идти по всей высоте ряда"
        assert "┊" in str(ghost.render())
