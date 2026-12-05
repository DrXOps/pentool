"""Attack results are batched: one repaint and one save worker per flush window.

At 10-20 results/s the old path appended and saved every result on its own:
the results table was repainted per result (measured 24 ms/frame at 17 rows/s,
~1 s of repaint per second), which starved mouse input. Rows are now queued and
painted once per `_RESULT_FLUSH_INTERVAL`, and their saves share one worker.
"""

from __future__ import annotations

import types

import pytest

from pentool.tui.screens.intruder import screen as intruder_screen
from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState


class _Table:
    def __init__(self) -> None:
        self.batches: list[list] = []

    def add_rows(self, rows) -> None:  # noqa: ANN001
        self.batches.append(list(rows))


class _Timer:
    def __init__(self, delay: float, callback) -> None:  # noqa: ANN001
        self.delay = delay
        self.callback = callback
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class _Panel:
    def __init__(self, state: _IntruderTabState) -> None:
        self.active_state = state


@pytest.fixture()
def bare(monkeypatch):  # noqa: ANN001, ANN201
    screen = object.__new__(IntruderScreen)
    tab = _IntruderTabState(tab_id="t1", tab_uid="uid-1")
    other = _IntruderTabState(tab_id="t2", tab_uid="uid-2")
    active = {"tab": tab}
    table = _Table()
    timers: list[_Timer] = []
    started: list[str] = []

    monkeypatch.setattr(IntruderScreen, "_active_tab", property(lambda self: active["tab"]))
    monkeypatch.setattr(screen, "_results_table", lambda: table, raising=False)
    monkeypatch.setattr(screen, "set_timer", lambda delay, cb: timers.append(_Timer(delay, cb)) or timers[-1])
    monkeypatch.setattr(
        screen,
        "_start_save_worker",
        lambda coro, name: (started.append(name), coro.close()),
    )
    monkeypatch.setattr(screen, "_get_api", lambda: None, raising=False)
    # the row builder needs a real IntruderResult; the shape is irrelevant here
    monkeypatch.setattr(intruder_screen, "row_from_result", lambda _result: (1, "p", 200, 10, 5, ""))
    monkeypatch.setattr(intruder_screen, "result_is_visible", lambda *_a, **_kw: True)

    return types.SimpleNamespace(
        screen=screen, tab=tab, other=other, active=active, table=table, timers=timers, started=started
    )


def test_results_are_queued_not_painted_per_result(bare) -> None:  # noqa: ANN001
    ctx = bare
    screen, tab, table, timers, started = ctx.screen, ctx.tab, ctx.table, ctx.timers, ctx.started

    screen._on_result(object(), tab)
    screen._on_result(object(), tab)

    assert table.batches == [], "no repaint per result"
    assert len(tab.pending_rows) == 2
    assert len(tab.pending_saves) == 2
    assert len(timers) == 1, "one flush per window, not one timer per result"
    assert started == [], "saving is batched with the flush"


def test_flush_paints_one_batch_and_saves_once(bare) -> None:  # noqa: ANN001
    ctx = bare
    screen, tab, table, started = ctx.screen, ctx.tab, ctx.table, ctx.started

    screen._on_result(object(), tab)
    screen._on_result(object(), tab)
    assert tab.flush_timer is not None

    screen._flush_results(tab)

    assert len(table.batches) == 1, "one add_rows for the whole batch"
    assert len(table.batches[0]) == 2
    assert tab.pending_rows == []
    assert tab.pending_saves == []
    assert tab.flush_timer is None
    assert len(started) == 1, "one save worker for the batch"


def test_background_tab_rows_are_not_painted(bare) -> None:  # noqa: ANN001
    """Only the visible tab has a mounted table; its rows come from filtered_results."""
    ctx = bare
    screen, other, table = ctx.screen, ctx.other, ctx.table

    screen._on_result(object(), other)

    assert other.pending_rows == []
    assert len(other.pending_saves) == 1
    assert table.batches == []


def test_rebuild_drops_queued_rows(bare) -> None:  # noqa: ANN001
    """A rebuild already contains every result — a queued flush must not double it."""
    ctx = bare
    screen, tab, timers = ctx.screen, ctx.tab, ctx.timers
    screen._on_result(object(), tab)
    assert tab.flush_timer is not None

    screen._paint_results = lambda *_a, **_kw: None  # type: ignore[method-assign]
    screen._rebuild_table_data()

    assert tab.pending_rows == []
    assert tab.flush_timer is None
    assert timers and timers[0].stopped


def test_flush_after_switch_does_not_paint_another_tab(bare) -> None:  # noqa: ANN001
    """Rows queued for a tab that is no longer visible must not land in the new one."""
    ctx = bare
    screen, tab, other, table = ctx.screen, ctx.tab, ctx.other, ctx.table
    screen._on_result(object(), tab)  # queued, timer armed
    ctx.active["tab"] = other  # the user switched tabs before the flush

    screen._flush_results(tab)

    assert table.batches == [], "the rows belong to the hidden tab"
    assert tab.pending_rows == []


async def test_results_are_loaded_per_tab(monkeypatch) -> None:  # noqa: ANN001
    """Results must be filtered by tab_uid, otherwise every tab shows the same rows."""
    screen = object.__new__(IntruderScreen)
    tab = _IntruderTabState(tab_id="t1", tab_uid="uid-1")
    calls: dict = {}

    class _Api:
        async def get_results_from_db(self, **kwargs):  # noqa: ANN003, ANN201
            calls.update(kwargs)
            return []

    monkeypatch.setattr(IntruderScreen, "_active_tab", property(lambda self: tab))
    monkeypatch.setattr(screen, "_redraw_results", lambda: None, raising=False)

    await screen._do_load_results(_Api())

    assert calls["tab_uid"] == "uid-1"
