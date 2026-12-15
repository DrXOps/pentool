"""Recon layout: one counter, resizable results block, stats card like Scanner.

Owner report (2026-12-15):

1. the results block must be narrowed by a quarter and made resizable;
2. three request counters were visible (two duplicates, one stale) - leave one,
   built from the same base elements as the Scanner's stats card.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.app import App, ComposeResult

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "recon" / "screen.py"
pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")

if PRO_SCREEN.is_file():
    from pentool.tui.screens.recon.screen import ReconScreen

    from pentool.tui.widgets.resizable import ResizableRow
    from pentool.tui.widgets.resize_handle import ResizeHandle


class _App(App):
    def compose(self) -> ComposeResult:
        yield ReconScreen()


_ASYNC = pytest.mark.asyncio


@_ASYNC
async def test_stats_card_replaces_the_toolbar_counter() -> None:
    app = _App()
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        screen = app.query_one(ReconScreen)

        assert not screen.query("#recon-req-counter"), "the old toolbar counter must be gone"
        stats = screen.query_one("#recon-stats")
        assert stats.has_class("card"), "the stats block must be a framed card like the Scanner's"

        for stat_id in (
            "#recon-stat-requests",
            "#recon-stat-speed",
            "#recon-stat-subdomains",
            "#recon-stat-endpoints",
        ):
            assert screen.query_one(stat_id).has_class("recon-stat"), stat_id

        assert screen.header_spec().counters == (), "the module header must not repeat the counter"


@_ASYNC
async def test_results_block_is_resizable_and_narrowed() -> None:
    app = _App()
    async with app.run_test(size=(200, 50)) as pilot:
        await pilot.pause()
        screen = app.query_one(ReconScreen)

        body = screen.query_one("#recon-body")
        assert isinstance(body, ResizableRow), "the results|log split must be a ResizableRow"
        ids = [child.id for child in body.panels]
        assert ids == ["recon-tabs", "recon-right-sidebar"], ids
        assert len(body.handles) == 1, "exactly one divider between results and the log"

        tabs = screen.query_one("#recon-tabs")
        sidebar = screen.query_one("#recon-right-sidebar")
        # 3fr : 2fr - the results block is narrower than half of the body.
        share = tabs.region.width / body.region.width
        assert 0.55 <= share <= 0.65, f"results take {share:.0%} of the body, expected ~60%"
        assert sidebar.region.width >= 18, "the log must not collapse below its minimum"
        assert tabs.region.width < body.region.width - sidebar.region.width + 3


@_ASYNC
async def test_dragging_the_divider_moves_the_split() -> None:
    app = _App()
    async with app.run_test(size=(200, 50)) as pilot:
        await pilot.pause()
        screen = app.query_one(ReconScreen)
        tabs = screen.query_one("#recon-tabs")
        before = tabs.region.width
        handle = screen.query_one(ResizeHandle)
        await pilot.mouse_down(handle)
        await pilot.hover(handle, offset=(30, 0))
        await pilot.mouse_up(handle)
        await pilot.pause()
        assert tabs.region.width != before, "the divider did not resize the results block"
