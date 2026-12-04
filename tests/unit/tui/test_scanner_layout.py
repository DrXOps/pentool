"""Scanner layout (BUG-37): findings on top of the log, details stacked on the right.

Owner request: drop the horizontal resize under the settings row, give the findings
table the whole left column (like Target's site tree), so the left column has two
blocks (table + log) and the right column three (request, proof, response) — with
up/down dividers inside the columns and one divider between them.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.app import App, ComposeResult

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "scanner" / "screen.py"

pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")

if PRO_SCREEN.is_file():
    from pentool.tui.screens.scanner.screen import ScannerScreen

    from pentool.tui.widgets.resizable import ResizableColumn, ResizableRow
    from pentool.tui.widgets.resize_handle import ResizeHandle


class _App(App):
    def compose(self) -> ComposeResult:
        yield ScannerScreen()


async def _mounted(pilot) -> ScannerScreen:  # noqa: ANN001
    for _ in range(40):
        await pilot.pause()
    return pilot.app.query_one(ScannerScreen)


async def test_settings_row_has_no_divider_under_it() -> None:
    app = _App()
    async with app.run_test(size=(140, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        body = screen.query_one(f"#scan-body-{tab_id}")
        assert [type(child).__name__ for child in body.children] == ["Horizontal", "ResizableRow"], (
            "settings row on top, then the results split — no resize line between them"
        )
        assert [child for child in body.children if isinstance(child, ResizeHandle)] == []


async def test_left_column_holds_the_table_and_the_log() -> None:
    app = _App()
    async with app.run_test(size=(140, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        left = screen.query_one(f"#scan-left-{tab_id}")

        assert isinstance(left, ResizableColumn)
        assert [panel.id for panel in left.panels] == [f"findings-panel-{tab_id}", f"log-panel-{tab_id}"]
        assert len(left.handles) == 1, "table ↔ log is the only divider in the left column"

        table = screen.query_one(f"#findings-table-{tab_id}")
        log = screen.query_one(f"#log-panel-{tab_id}")
        assert table.size.height > log.size.height, "the table takes the larger share (ratio 2:1)"


async def test_right_column_stacks_request_proof_response() -> None:
    app = _App()
    async with app.run_test(size=(140, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        right = screen.query_one(f"#detail-panel-{tab_id}")

        assert isinstance(right, ResizableColumn)
        assert [panel.id for panel in right.panels] == [
            f"detail-request-col-{tab_id}",
            f"detail-proof-col-{tab_id}",
            f"detail-response-col-{tab_id}",
        ]
        assert len(right.handles) == 2, "three stacked panes need two dividers"


async def test_the_two_columns_are_one_resizable_row() -> None:
    app = _App()
    async with app.run_test(size=(140, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        main = screen.query_one(f"#scan-main-{tab_id}")

        assert isinstance(main, ResizableRow)
        columns = [child for child in main.panels if isinstance(child, ResizableColumn)]
        assert len(columns) == 2
        assert len(main.handles) == 1, "left ↔ right is the single vertical divider"
