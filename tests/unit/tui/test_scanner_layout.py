"""Scanner layout (BUG-37): findings left, log right, details hidden until chosen.

The owner's correction after the first attempt: the settings row is fixed on top (no
resize line under it), the scan log sits to the RIGHT of the findings table, and the
request/proof/response row takes no space until a finding is selected.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.app import App, ComposeResult

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "scanner" / "screen.py"

pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")

if PRO_SCREEN.is_file():
    from pentool.tui.screens.scanner.screen import ScannerScreen

    from pentool.tui.widgets.resizable import ResizableRow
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
        assert [type(child).__name__ for child in body.children] == ["Horizontal", "Vertical"], (
            "settings row on top, then the results — no resize line between them"
        )
        assert [child for child in body.children if isinstance(child, ResizeHandle)] == []


async def test_findings_table_and_log_share_the_row() -> None:
    app = _App()
    async with app.run_test(size=(140, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        upper = screen.query_one(f"#upper-row-{tab_id}")

        assert isinstance(upper, ResizableRow)
        assert [panel.id for panel in upper.panels] == [f"findings-panel-{tab_id}", f"log-panel-{tab_id}"], (
            "the log is to the RIGHT of the table, not below it"
        )
        assert len(upper.handles) == 1

        table = screen.query_one(f"#findings-table-{tab_id}")
        findings = screen.query_one(f"#findings-panel-{tab_id}")
        log_panel = screen.query_one(f"#log-panel-{tab_id}")
        assert findings.size.width > log_panel.size.width, "the table is the wide side (ratio 2:1)"
        assert findings.region.y == log_panel.region.y, "same row: the log is to the RIGHT, not below"
        assert table.size.height > 0


async def test_detail_row_is_hidden_until_a_finding_is_selected() -> None:
    app = _App()
    async with app.run_test(size=(140, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        detail = screen.query_one(f"#detail-panel-{tab_id}")

        assert isinstance(detail, ResizableRow)
        assert [panel.id for panel in detail.panels] == [
            f"detail-request-col-{tab_id}",
            f"detail-proof-col-{tab_id}",
            f"detail-response-col-{tab_id}",
        ]
        assert len(detail.handles) == 2
        assert detail.display is False, "request/proof/response stay hidden until a finding is chosen"
        assert detail.styles.height.value == 0
