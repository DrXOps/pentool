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
        # A block hidden by its own CSS (`display: none`, e.g. the Scanner detail panel
        # before a finding is selected) has a zero region by design — only blocks that
        # are meant to be on screen must have a size.
        visible = [panel for panel in panels if panel.display]
        for panel in visible:
            assert panel.region.width > 0 and panel.region.height > 0, (
                f"{name}: блок #{panel.id or type(panel).__name__} схлопнут в "
                f"{panel.region.width}×{panel.region.height}"
            )
        for index, handle in enumerate(handles):
            left, right = panels[index], panels[index + 1]
            assert isinstance(handle, ResizeHandle)
            if not (left.display and right.display):
                continue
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


async def test_scanner_keeps_its_layout(monkeypatch) -> None:
    """The PRO Scanner builds its tab body in three staged passes.

    That is why it has its own test instead of a hotkey entry: the wrappers are mounted
    empty and get their dividers from an explicit `_install_dividers()` call once the
    children exist, so the whole chain (body → results → upper/detail) has to be checked
    after the last pass, with the PRO licence in place.
    """
    import pentool.core.license
    from pentool.core.license import LicenseInfo
    from pentool.tui.app import PentoolApp

    monkeypatch.setattr(
        pentool.core.license,
        "get_session_license",
        lambda: LicenseInfo(valid=True, plan="pro", features=["scanner_pro"]),
    )

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(170, 46)) as pilot:
        await pilot.pause()
        app.action_switch_module("scanner")
        screen = None
        for _ in range(120):
            await pilot.pause()
            screen = app.module_screen("scanner")
            if screen is not None and getattr(screen, "_active_tab_id", None) is not None:
                break
        assert screen is not None, "экран Scanner не смонтировался"

        # The tab body is filled by three deferred passes; wait for the last one to land.
        for _ in range(120):
            await pilot.pause()
            if any(w.panels for w in _wrappers(app)):
                break
        _assert_layout(app, "scanner")
