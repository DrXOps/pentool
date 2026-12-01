"""Layout wrappers on real screens: dividers where they belong, panels not collapsed.

`test_resizable.py` pins the wrapper's own contract on a synthetic row. This file checks
the screens that were migrated onto it: every divider is between two blocks, the blocks
do not overlap, and none of them has collapsed to zero — the failure mode a hand-placed
`ResizeHandle("left-id", "right-id")` produced whenever an id drifted from compose (the
line stayed, the panels stopped responding).

The screens are opened with the same module hotkey a user presses, in one app instance:
that is also what the lazy sub-tab machinery does in production.
"""

from __future__ import annotations

from textual.app import App

from pentool.tui.widgets.resizable import ResizableColumn, ResizableRow
from pentool.tui.widgets.resize_handle import ResizeHandle

#: hotkey → screen name (the Utils sub-tabs use their own letters)
MIGRATED = {
    "C": "comparer",
    "D": "decoder",
    "Q": "sequencer",
    "P": "proxy",
    "R": "repeater",
    "T": "target",
    "I": "intruder",
}


def _wrappers(app: App) -> list[ResizableRow | ResizableColumn]:
    """Wrappers that are actually on screen.

    Utils keeps the other sub-tabs mounted (that is what makes returning to them
    instant), so the query also returns the hidden panes — and a hidden pane's
    blocks are 0×0 by definition, which would make this check meaningless.
    """
    found = [*app.query(ResizableRow), *app.query(ResizableColumn)]
    return [w for w in found if w.region.width > 0 and w.region.height > 0]


def _assert_layout(app: App, name: str) -> None:
    wrappers = _wrappers(app)
    assert wrappers, f"{name}: ни одной обёртки — миграция раскладки потерялась"

    for wrapper in wrappers:
        panels = wrapper.panels
        handles = wrapper.handles
        assert len(handles) == max(0, len(panels) - 1), (
            f"{name}: у {type(wrapper).__name__} {len(panels)} блоков и {len(handles)} линий"
        )
        for panel in panels:
            assert panel.region.width > 0 and panel.region.height > 0, (
                f"{name}: блок #{panel.id or type(panel).__name__} схлопнут в "
                f"{panel.region.width}×{panel.region.height}"
            )
        for index, handle in enumerate(handles):
            left, right = panels[index], panels[index + 1]
            assert isinstance(handle, ResizeHandle)
            if isinstance(wrapper, ResizableRow):
                assert left.region.x < handle.region.x < right.region.x, (
                    f"{name}: линия не между блоками по X ({left.region.x}, {handle.region.x}, {right.region.x})"
                )
            else:
                assert left.region.y < handle.region.y < right.region.y, (
                    f"{name}: линия не между блоками по Y ({left.region.y}, {handle.region.y}, {right.region.y})"
                )


async def test_migrated_screens_keep_their_layout() -> None:
    from pentool.tui.app import PentoolApp

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 44)) as pilot:
        await pilot.pause()
        for key, name in MIGRATED.items():
            await pilot.press(key)
            for _ in range(30):
                await pilot.pause()
            _assert_layout(app, name)
