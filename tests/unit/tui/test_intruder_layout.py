"""Intruder layout: Results under Positions in a resizable left column.

Owner request:

1. the results block is half as wide and resizable (a column divider);
2. the left column holds two blocks — Positions and Results;
3. the right column holds the same three blocks, full height, and Payloads is
   the one that grows;
4. the Start/Stop box gets the title "Settings / Actions";
5. the Start/Stop box and Progress are a third shorter than before.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.app import App, ComposeResult

INTRUDER_SCREEN = Path(__file__).resolve().parents[3] / "pentool" / "tui" / "screens" / "intruder" / "screen.py"

if INTRUDER_SCREEN.is_file():
    from pentool.tui.screens.intruder.screen import IntruderScreen
    from pentool.tui.widgets.resize_handle import ResizeHandle


class _App(App):
    def compose(self) -> ComposeResult:
        yield IntruderScreen()


@pytest.mark.asyncio
async def test_left_column_holds_positions_and_results() -> None:
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen = app.query_one(IntruderScreen)
        tid = screen._tc_panel.active_tab_id
        for _ in range(120):
            if screen.query(f"#results-table-{tid}"):
                break
            await pilot.pause()
        for _ in range(5):
            await pilot.pause()

        left = screen.query_one(f"#left-col-{tid}")
        ids = [child.id for child in left.panels]
        assert ids == [f"positions-panel-{tid}", f"results-area-{tid}"], ids
        assert len(left.handles) == 1, "Positions|Results must be resizable"

        top = screen.query_one(f"#top-area-{tid}")
        assert [child.id for child in top.panels] == [f"left-col-{tid}", f"body-right-{tid}"], (
            "the row divider must sit between the left column and the right column"
        )


@pytest.mark.asyncio
async def test_results_are_about_half_as_wide_as_the_body() -> None:
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen = app.query_one(IntruderScreen)
        tid = screen._tc_panel.active_tab_id
        for _ in range(120):
            if screen.query(f"#results-table-{tid}"):
                break
            await pilot.pause()
        for _ in range(5):
            await pilot.pause()

        top = screen.query_one(f"#top-area-{tid}")
        results = screen.query_one(f"#results-area-{tid}")
        assert abs(results.region.width - top.region.width // 2) <= 2, (
            f"results {results.region.width} is not half of the body {top.region.width}"
        )
        # The filter and the table must fit the narrow column.
        screen.query_one(f"#intruder-filter-bar-{tid}")
        table = screen.query_one(f"#results-table-{tid}")
        assert table.region.x >= results.region.x
        assert table.region.x + table.region.width <= results.region.x + results.region.width


@pytest.mark.asyncio
async def test_right_column_is_full_height_and_payloads_is_the_growing_block() -> None:
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen = app.query_one(IntruderScreen)
        tid = screen._tc_panel.active_tab_id
        for _ in range(120):
            if screen.query(f"#results-table-{tid}"):
                break
            await pilot.pause()
        for _ in range(5):
            await pilot.pause()

        right = screen.query_one(f"#body-right-{tid}")
        top = screen.query_one(f"#top-area-{tid}")
        actions = screen.query_one(f"#actions-box-{tid}")
        payloads = screen.query_one(f"#payloads-panel-{tid}")
        progress = screen.query_one(f"#progress-box-{tid}")

        assert right.region.height == top.region.height, "the right column must fill the top area"
        assert [child.id for child in right.children] == [
            f"actions-box-{tid}",
            f"payloads-panel-{tid}",
            f"progress-box-{tid}",
        ]
        assert payloads.region.height > actions.region.height
        assert payloads.region.height > progress.region.height
        assert payloads.region.height > actions.region.height + progress.region.height, (
            "Payloads must take the height freed by the two shorter blocks"
        )


@pytest.mark.asyncio
async def test_actions_and_progress_are_a_third_shorter() -> None:
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen = app.query_one(IntruderScreen)
        tid = screen._tc_panel.active_tab_id
        for _ in range(120):
            if screen.query(f"#results-table-{tid}"):
                break
            await pilot.pause()
        for _ in range(5):
            await pilot.pause()

        actions = screen.query_one(f"#actions-box-{tid}")
        progress = screen.query_one(f"#progress-box-{tid}")
        # Before: both stretched to ~9-10 rows (1fr each). Now: fixed, a third less.
        assert actions.region.height <= 6, f"actions box is {actions.region.height} rows"
        assert progress.region.height <= 7, f"progress box is {progress.region.height} rows"


@pytest.mark.asyncio
async def test_actions_box_has_a_settings_title() -> None:
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen = app.query_one(IntruderScreen)
        tid = screen._tc_panel.active_tab_id
        for _ in range(120):
            if screen.query(f"#results-table-{tid}"):
                break
            await pilot.pause()
        for _ in range(5):
            await pilot.pause()

        box = screen.query_one(f"#actions-box-{tid}")
        first = box.children[0]
        assert type(first).__name__ == "Static"
        assert "Settings / Actions" in str(first.render())


@pytest.mark.asyncio
async def test_column_divider_moves_the_split_between_columns() -> None:
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen = app.query_one(IntruderScreen)
        tid = screen._tc_panel.active_tab_id
        for _ in range(120):
            if screen.query(f"#results-table-{tid}"):
                break
            await pilot.pause()
        for _ in range(5):
            await pilot.pause()

        top = screen.query_one(f"#top-area-{tid}")
        handle = top.handles[0]
        assert isinstance(handle, ResizeHandle)
        left = screen.query_one(f"#left-col-{tid}")
        right = screen.query_one(f"#body-right-{tid}")
        before = (left.region.width, right.region.width)

        handle._move_to(60)
        await pilot.pause()
        await pilot.pause()

        after = (left.region.width, right.region.width)
        assert after != before, "dragging the column divider did not change the split"
        assert after[0] > 0 and after[1] > 0, "the split collapsed a column"
