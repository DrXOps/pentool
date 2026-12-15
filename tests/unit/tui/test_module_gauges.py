"""Module progress bars: the dashboard CPU scale, half its height.

Owner request (2026-12-15): "the progress bars in Recon and Scanner (besides
Intruder) must be unified - the only difference between the progress bars in
modules and the dashboard is the height". Then, after seeing them:

"the height is excessive; it must be twice as low as in the dashboard, while
yours is twice as high now" — the dashboard draws its scale in one full-height
row, so the module gauge is one row of **half-height** blocks (``▄``/``▁``,
``MODULE_GAUGE_SLIM``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.app import App, ComposeResult

from pentool.tui.widgets.gauge import (
    FILLED,
    HALF_EMPTY,
    HALF_FILLED,
    MODULE_GAUGE_HEIGHT,
    MODULE_GAUGE_SLIM,
    GaugeBar,
)

REPO = Path(__file__).resolve().parents[3]
PRO_RECON = REPO / "pro" / "pentool" / "tui" / "screens" / "recon" / "screen.py"
PRO_SCANNER = REPO / "pro" / "pentool" / "tui" / "screens" / "scanner" / "screen.py"

pytestmark = pytest.mark.skipif(not PRO_RECON.is_file(), reason="PRO tree not checked out")


def _assert_gauge_look(widget: GaugeBar, *, height: int) -> None:
    lines = str(widget.content).splitlines()
    assert len(lines) == height, f"the gauge draws {len(lines)} rows, expected {height}"
    assert HALF_FILLED in lines[0] or HALF_EMPTY in lines[0], (
        "a module gauge must be drawn with the half-height blocks (half the dashboard's height)"
    )
    assert FILLED not in lines[0], "a full-height block is twice the requested height"
    assert "%" in lines[0], "the percent caption is missing"


@pytest.mark.asyncio
async def test_recon_progress_is_the_shared_gauge_at_module_height() -> None:
    from pentool.tui.screens.recon.screen import ReconScreen

    class _App(App):
        def compose(self) -> ComposeResult:
            yield ReconScreen()

    app = _App()
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        screen = app.query_one(ReconScreen)
        gauge = screen.query_one("#recon-progress", GaugeBar)
        _assert_gauge_look(gauge, height=MODULE_GAUGE_HEIGHT)
        assert gauge.region.height == MODULE_GAUGE_HEIGHT

        gauge.set_progress(50, 100)
        await pilot.pause()
        assert "%" in str(gauge.content).splitlines()[0]
        assert "50%" in str(gauge.content)


@pytest.mark.asyncio
async def test_scanner_progress_is_the_shared_gauge_at_module_height() -> None:
    from pentool.tui.screens.scanner.screen import ScannerScreen

    class _App(App):
        def compose(self) -> ComposeResult:
            yield ScannerScreen()

    app = _App()
    async with app.run_test(size=(170, 45)) as pilot:
        for _ in range(40):
            await pilot.pause()
        screen = app.query_one(ScannerScreen)
        tab_id = screen._active_tab_id
        gauge = screen.query_one(f"#scan-progress-{tab_id}", GaugeBar)
        _assert_gauge_look(gauge, height=MODULE_GAUGE_HEIGHT)
        assert gauge.region.height == MODULE_GAUGE_HEIGHT


@pytest.mark.asyncio
async def test_intruder_progress_is_the_shared_gauge_at_module_height() -> None:
    from textual.widgets import TabbedContent

    from pentool.tui.screens.intruder.screen import IntruderScreen

    class _App(App):
        def compose(self) -> ComposeResult:
            yield IntruderScreen()

    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen = app.query_one(IntruderScreen)
        panel = screen.query_one(TabbedContent)
        tid = panel.active
        pane = panel.get_pane(tid)
        for _ in range(120):
            if pane.query(f"#attack-progress-{tid}"):
                break
            await pilot.pause()
        gauge = pane.query_one(f"#attack-progress-{tid}", GaugeBar)
        _assert_gauge_look(gauge, height=MODULE_GAUGE_HEIGHT)
        assert gauge.region.height == MODULE_GAUGE_HEIGHT


def test_no_module_constructs_a_textual_progress_bar() -> None:
    """Every module progress bar goes through the shared gauge."""
    for path in (
        PRO_RECON,
        PRO_SCANNER,
        REPO / "pentool" / "tui" / "screens" / "intruder" / "screen.py",
        REPO / "pentool" / "tui" / "screens" / "intruder" / "attack_runner.py",
    ):
        source = path.read_text(encoding="utf-8")
        assert "ProgressBar" not in source, f"{path.name} still builds a Textual ProgressBar"
        assert "GaugeBar" in source, f"{path.name} does not use the shared gauge"


def test_the_dashboard_keeps_its_full_height_scale() -> None:
    """The dashboard is the reference: a full-height row, same blocks and palette."""
    from pentool.tui.screens.dashboard.live_dashboard import _color_by_percent, _hbar

    assert _hbar(50, 100, 10) == FILLED * 5 + "░" * 5
    assert _color_by_percent(10) == "green"
    assert _color_by_percent(90) == "red"


def test_the_module_gauge_is_half_the_dashboard_height() -> None:
    """One row of half-height blocks = half the height of the dashboard's bar."""
    assert MODULE_GAUGE_SLIM is True
    assert MODULE_GAUGE_HEIGHT == 1
