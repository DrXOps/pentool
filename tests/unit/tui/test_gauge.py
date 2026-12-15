"""The shared gauge: one scale for the dashboard and every module progress bar.

Owner request (2026-12-15): the progress bars in Intruder/Recon/Scanner must
look like the dashboard's CPU scale (blocks + percent), and the only difference
between places is the height. These tests pin the drawing, the values and the
widget API the screens depend on.
"""

from __future__ import annotations

import pytest

from pentool.tui.widgets.gauge import (
    EMPTY,
    FILLED,
    HALF_EMPTY,
    HALF_FILLED,
    MODULE_GAUGE_HEIGHT,
    MODULE_GAUGE_SLIM,
    GaugeBar,
    color_by_percent,
    gauge_markup,
    hbar,
    percent_of,
)


def test_empty_value_has_no_filled_block() -> None:
    assert FILLED not in hbar(0.0, 100.0, 10)


def test_full_value_fills_every_block() -> None:
    assert hbar(100.0, 100.0, 10) == FILLED * 10


def test_half_value_fills_half_the_blocks() -> None:
    assert hbar(50.0, 100.0, 10) == FILLED * 5 + EMPTY * 5


def test_width_is_exact() -> None:
    assert len(hbar(30.0, 100.0, 20)) == 20
    assert len(hbar(0.0, 0.0, 5)) == 5


def test_zero_max_value_does_not_divide_by_zero() -> None:
    assert hbar(0.0, 0.0, 5) == EMPTY * 5


def test_values_are_clamped() -> None:
    assert hbar(150.0, 100.0, 10) == FILLED * 10
    assert hbar(-20.0, 100.0, 10) == EMPTY * 10
    assert percent_of(150, 100) == 100.0
    assert percent_of(-5, 100) == 0.0


def test_resource_palette_thresholds() -> None:
    assert color_by_percent(0) == "green"
    assert color_by_percent(49) == "green"
    assert color_by_percent(50) == "yellow"
    assert color_by_percent(79) == "yellow"
    assert color_by_percent(80) == "red"
    assert color_by_percent(100) == "red"


def test_progress_palette_never_turns_red_at_the_end() -> None:
    """A nearly finished job must not look like an alarm (invert=True)."""
    assert color_by_percent(10, invert=True) == "yellow"
    assert color_by_percent(50, invert=True) == "green"
    assert color_by_percent(100, invert=True) == "green"
    assert all(color_by_percent(pct, invert=True) != "red" for pct in range(0, 101, 5))


def test_markup_matches_the_cpu_line_shape() -> None:
    text = gauge_markup(43.0, 100.0, 10, invert=True)
    assert text.startswith("[yellow]")
    assert FILLED in text and EMPTY in text
    assert "43%" in text
    assert text.endswith("[/bold]")

    labelled = gauge_markup(43.0, 100.0, 10, label="CPU")
    assert labelled.startswith("CPU [")

    bare = gauge_markup(43.0, 100.0, 10, show_percent=False)
    assert "%" not in bare


@pytest.mark.asyncio
async def test_gauge_bar_widget_shows_percent_and_follows_progress() -> None:
    from textual.app import App, ComposeResult

    class _App(App):
        def compose(self) -> ComposeResult:
            yield GaugeBar(id="gauge", total=100, value=0)

    app = _App()
    async with app.run_test(size=(80, 10)) as pilot:
        await pilot.pause()
        bar = app.query_one("#gauge", GaugeBar)
        assert "0%" in str(bar.content)
        assert bar.progress == 0

        bar.set_progress(50, 100)
        await pilot.pause()
        assert "50%" in str(bar.content)
        assert bar.progress == 50

        bar.advance(25)
        await pilot.pause()
        assert "75%" in str(bar.content)

        bar.reset()
        await pilot.pause()
        assert bar.progress == 0
        assert "0%" in str(bar.content)


@pytest.mark.asyncio
async def test_gauge_bar_is_height_aware_and_wider_on_a_wider_terminal() -> None:
    from textual.app import App, ComposeResult

    class _App(App):
        def compose(self) -> ComposeResult:
            yield GaugeBar(id="gauge", total=100, value=50, height=2)
            yield GaugeBar(id="thin", total=100, value=50)

    app = _App()
    async with app.run_test(size=(80, 10)) as pilot:
        await pilot.pause()
        thick = app.query_one("#gauge", GaugeBar)
        thin = app.query_one("#thin", GaugeBar)

        lines = str(thick.content).splitlines()
        assert len(lines) == 2, "a height-2 gauge must draw two rows of blocks"
        assert len(str(thin.content).splitlines()) == 1

        narrow_blocks = str(thin.content).count(FILLED) + str(thin.content).count(EMPTY)

    app2 = _App()
    async with app2.run_test(size=(140, 10)) as pilot:
        await pilot.pause()
        wide = str(app2.query_one("#thin", GaugeBar).content)
        wide_blocks = wide.count(FILLED) + wide.count(EMPTY)

    assert wide_blocks > narrow_blocks, "the scale must follow the widget width"


def test_the_toolbar_factory_returns_the_unified_gauge() -> None:
    from pentool.tui.widgets.toolbar import Toolbar

    bar = Toolbar.progress("p", total=50)
    assert isinstance(bar, GaugeBar)
    assert bar.total == 50


def test_slim_scale_uses_half_height_blocks() -> None:
    """A module gauge is the same scale drawn in the lower half of the row."""
    assert hbar(50.0, 100.0, 10, slim=True) == HALF_FILLED * 5 + HALF_EMPTY * 5
    assert hbar(100.0, 100.0, 10, slim=True) == HALF_FILLED * 10
    assert hbar(0.0, 100.0, 10, slim=True) == HALF_EMPTY * 10
    assert len(hbar(30.0, 100.0, 20, slim=True)) == 20


def test_slim_markup_keeps_the_caption_and_colour() -> None:
    text = gauge_markup(50.0, 100.0, 10, invert=True, slim=True)
    assert HALF_FILLED in text and HALF_EMPTY in text
    assert FILLED not in text and EMPTY not in text
    assert "50%" in text
    assert text.startswith("[green]")


@pytest.mark.asyncio
async def test_a_slim_gauge_is_one_row_and_half_height() -> None:
    """Module gauge: one row of half-height blocks, never a tall bar."""
    from textual.app import App, ComposeResult

    class _App(App):
        def compose(self) -> ComposeResult:
            yield GaugeBar(id="gauge", total=100, value=50, slim=MODULE_GAUGE_SLIM, height=MODULE_GAUGE_HEIGHT)

    app = _App()
    async with app.run_test(size=(80, 10)) as pilot:
        await pilot.pause()
        gauge = app.query_one("#gauge", GaugeBar)
        lines = str(gauge.content).splitlines()
        assert len(lines) == 1, "a slim gauge is one row"
        assert HALF_FILLED in lines[0] and HALF_EMPTY in lines[0]
        assert FILLED not in lines[0], "full-height blocks would double the height"
        assert "50%" in lines[0]
        assert gauge.region.height == 1


@pytest.mark.asyncio
async def test_a_slim_gauge_ignores_a_taller_requested_height() -> None:
    """Stacking half blocks would double the height again — slim stays one row."""
    from textual.app import App, ComposeResult

    class _App(App):
        def compose(self) -> ComposeResult:
            yield GaugeBar(id="gauge", total=100, value=50, slim=True, height=2)

    app = _App()
    async with app.run_test(size=(80, 10)) as pilot:
        await pilot.pause()
        gauge = app.query_one("#gauge", GaugeBar)
        assert len(str(gauge.content).splitlines()) == 1
        assert gauge.region.height == 1
