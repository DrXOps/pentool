"""Intruder must appear whole on its first visible frame.

The tab strip is created by a frame-deferred `add_pane` retry, the body by the
`TabCreated` message and restored tabs by a worker. Revealing the screen right
after `compose()` painted the tabs, the module header and an empty pane for
several frames — the owner's "Intruder opens half-loaded". This pins the fix:
`wait_until_ready()` holds the reveal until the active tab's body is mounted,
and the first visible frame carries the whole layout.
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp


async def _wait_for_screen(app: PentoolApp, module_id: str, pilot, loops: int = 80):
    screen = None
    for _ in range(loops):
        await pilot.pause()
        screen = app.module_screen(module_id)
        if screen is not None:
            return screen
    return screen


@pytest.mark.asyncio
async def test_first_visible_intruder_frame_is_complete() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 44)) as pilot:
        await pilot.pause()
        app.action_switch_module("intruder")
        screen = await _wait_for_screen(app, "intruder", pilot)
        assert screen is not None, "Intruder screen did not mount"
        # The screen is revealed only after its active tab body was mounted.
        tab = screen._active_tab
        assert tab is not None, "Intruder has no active tab after the reveal"
        body = screen.query_one(f"#tab-body-{tab.tab_id}")
        assert body.region.height > 0 and body.region.width > 0, (
            "the active tab body is 0×0 on the first visible frame — the pane is half-built"
        )
        # The panels inside the body (template, payloads, results) have a real
        # region too: the frame is not just an empty container.
        for selector in (
            f"#template-panel-{tab.tab_id}",
            f"#payloads-panel-{tab.tab_id}",
            f"#results-area-{tab.tab_id}",
        ):
            widget = screen.query_one(selector)
            assert widget.region.height > 0, f"{selector} has no height on the first visible frame"
