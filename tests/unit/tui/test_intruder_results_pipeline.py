"""Unit tests for the Intruder results pipeline (QUALITY-PLAN Q4).

Drives `ResultsPipeline` through a fake host protocol (no Textual DOM): intake and
batching, flush/save workers, cancellation, clearing, table painting, row lookup,
loading from SQL and the error/survival paths.
"""

from __future__ import annotations

from types import SimpleNamespace

from textual.css.query import NoMatches

from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
from pentool.storage.intruder_models import IntruderResult
from pentool.tui.screens.intruder.results_pipeline import (
    RESULT_COL_NAMES,
    RESULT_FLUSH_INTERVAL,
    ResultsPipeline,
)
from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState, _TabId


def _result(number: int, *, status: int = 200, payload: str = "p", request_raw: str | None = None) -> IntruderResult:
    return IntruderResult(
        id=f"res-{number}",
        attack_id="attack-1",
        request_number=number,
        payload_values=[payload],
        request_raw=request_raw or f"GET /?q={payload} HTTP/1.1\r\nHost: t.test\r\n\r\n",
        response_status=status,
        response_length=3,
        response_time_ms=5,
    )


class _Table:
    def __init__(self) -> None:
        self.batches: list[list] = []
        self.cleared = 0
        self.data = None

    def add_rows(self, rows) -> None:  # noqa: ANN001
        self.batches.append(list(rows))

    def clear_data(self) -> None:
        self.cleared += 1
        self.data = None

    def set_data(self, arrow) -> None:  # noqa: ANN001
        self.data = arrow


class _Timer:
    def __init__(self, delay: float, callback, *, fail_stop: bool = False) -> None:
        self.delay = delay
        self.callback = callback
        self.stopped = False
        self.fail_stop = fail_stop

    def stop(self) -> None:
        if self.fail_stop:
            raise RuntimeError("timer already fired")
        self.stopped = True


class _ProgressLabel:
    def __init__(self) -> None:
        self.values: list[str] = []

    def update(self, value: str) -> None:
        self.values.append(value)


class _Gauge:
    def __init__(self) -> None:
        self.resets: list[int] = []

    def reset(self, value: int) -> None:
        self.resets.append(value)


class _Host:
    """Fake screen implementing the narrow ResultsHost surface."""

    _TabId = _TabId

    def __init__(self, tab: _IntruderTabState | None) -> None:
        self.active = tab
        self.table = _Table()
        self.timers: list[_Timer] = []
        self.started: list[tuple[object, str]] = []
        self.refresh_calls = 0
        self.api = None
        self.app = SimpleNamespace(project_id=42)
        self.widgets: dict[str, object] = {}
        self.paint_calls: list[tuple] = []
        self.limit_notes_cleared: list[object] = []
        self.redraw_calls = 0
        self.pipeline = ResultsPipeline(self)

    @property
    def _active_tab(self):  # noqa: ANN201
        return self.active

    @staticmethod
    def _wid(tab_id: str, suffix: str) -> str:
        return f"{suffix}-{tab_id}"

    def _get_api(self):  # noqa: ANN202
        return self.api

    def _results_table(self):  # noqa: ANN202
        return self.table

    def _paint_results(self, results, table, tab) -> None:  # noqa: ANN001
        self.paint_calls.append((list(results), table, tab))

    def _cancel_result_flush(self, tab) -> None:  # noqa: ANN001
        self.pipeline.cancel_result_flush(tab)

    def _clear_limit_note(self, tab) -> None:  # noqa: ANN001
        self.limit_notes_cleared.append(tab)

    def _redraw_results(self) -> None:
        self.redraw_calls += 1

    def _start_save_worker(self, coro, name: str) -> None:  # noqa: ANN001
        self.started.append((coro, name))
        coro.close()

    def _result_at_row(self, table, row_index: int):  # noqa: ANN001, ANN202
        return self.pipeline.result_at_row(table, row_index)

    def _show_detail(self, result) -> None:  # noqa: ANN001
        self.pipeline.show_detail(result)

    def _write_csv(self, path: str, rows: list[list]):  # noqa: ANN202
        return self.pipeline.write_csv(path, rows)

    def _do_load_results(self, api, order_by=None, order_dir="desc"):  # noqa: ANN001, ANN202
        return self.pipeline.do_load_results(api, order_by, order_dir)

    def _sort_table_sql(self, *args, **kwargs) -> None:
        return None

    def _payload_prefix(self) -> str:
        return ""

    def refresh_header(self) -> None:
        self.refresh_calls += 1

    def notify_user(self, message: str, **kwargs) -> None:  # noqa: ANN003
        return None

    def run_worker(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        return None

    def call_after_refresh(self, callback, *args) -> None:  # noqa: ANN001
        return None

    def set_timer(self, delay: float, callback, *, fail_stop: bool = False) -> _Timer:  # noqa: ANN001
        timer = _Timer(delay, callback, fail_stop=fail_stop)
        self.timers.append(timer)
        return timer

    def query_one(self, selector: str, expect_type=None, /, **kwargs):  # noqa: ANN001, ANN202
        name = selector.lstrip("#")
        if name in self.widgets:
            return self.widgets[name]
        raise NoMatches(f"no widget {selector}")


def _host(tab: _IntruderTabState | None = None) -> tuple[_Host, _IntruderTabState]:
    tab = tab or _IntruderTabState(tab_id="t1", tab_uid="uid-1")
    host = _Host(tab)
    host.widgets[f"progress-label-{tab.tab_id}"] = _ProgressLabel()
    host.widgets[f"attack-progress-{tab.tab_id}"] = _Gauge()
    return host, tab


def test_on_result_appends_and_arms_one_flush_timer() -> None:
    host, tab = _host()
    pipeline = host.pipeline

    pipeline.handle_result(_result(1), tab)
    pipeline.handle_result(_result(2), tab)

    assert [r.request_number for r in tab.all_results] == [1, 2]
    assert [r.request_number for r in tab.pending_saves] == [1, 2]
    assert [r.request_number for r in tab.filtered_results] == [1, 2]
    assert len(tab.pending_rows) == 2
    assert host.table.batches == [], "no repaint per result"
    assert len(host.timers) == 1, "one flush per window, not one timer per result"
    assert host.timers[0].delay == RESULT_FLUSH_INTERVAL
    assert host.started == [], "saving is batched with the flush"


def test_background_tab_queues_saves_but_no_rows() -> None:
    host, active_tab = _host()
    other = _IntruderTabState(tab_id="t2", tab_uid="uid-2")

    host.pipeline.handle_result(_result(1), other)

    assert len(other.all_results) == 1
    assert len(other.pending_saves) == 1
    assert other.pending_rows == [], "a background tab has no mounted table to paint"
    assert host.table.batches == []
    assert active_tab.all_results == []


def test_flush_paints_batch_saves_once_and_refreshes_header() -> None:
    host, tab = _host()
    pipeline = host.pipeline
    pipeline.handle_result(_result(1), tab)
    pipeline.handle_result(_result(2), tab)

    pipeline.flush_results(tab)

    assert len(host.table.batches) == 1, "one add_rows for the whole batch"
    assert len(host.table.batches[0]) == 2
    assert tab.pending_rows == []
    assert tab.pending_saves == []
    assert tab.flush_timer is None
    assert len(host.started) == 1, "one save worker for the batch"
    assert host.started[0][1].startswith("intruder-save-results-")
    assert host.refresh_calls >= 1, "flush refreshes the header/buttons"


def test_flush_after_tab_switch_does_not_paint_another_tab() -> None:
    host, tab = _host()
    other = _IntruderTabState(tab_id="t2", tab_uid="uid-2")
    pipeline = host.pipeline
    pipeline.handle_result(_result(1), tab)

    host.active = other
    pipeline.flush_results(tab)

    assert host.table.batches == [], "rows belong to the hidden tab"
    assert tab.pending_rows == []
    assert tab.pending_saves == []


async def test_save_results_batch_saves_each_and_continues_after_error() -> None:
    host, tab = _host()
    saved: list[dict] = []

    class _Api:
        async def save_result(self, result, project_id=None, tab_uid=""):  # noqa: ANN001, ANN201
            saved.append({"result": result, "project_id": project_id, "tab_uid": tab_uid})
            if result.request_number == 1:
                raise RuntimeError("db hiccup")

    host.api = _Api()
    first, second = _result(1), _result(2)

    await host.pipeline.save_results_batch([first, second], tab)

    assert [item["result"].request_number for item in saved] == [1, 2], "one failure must not drop the rest"
    assert all(item["project_id"] == 42 for item in saved)
    assert all(item["tab_uid"] == "uid-1" for item in saved)


def test_cancel_result_flush_stops_timer_and_clears_rows() -> None:
    host, tab = _host()
    pipeline = host.pipeline
    pipeline.handle_result(_result(1), tab)
    timer = tab.flush_timer
    assert timer is not None

    pipeline.cancel_result_flush(tab)

    assert timer.stopped is True
    assert tab.flush_timer is None
    assert tab.pending_rows == []


def test_cancel_result_flush_handles_a_dead_timer() -> None:
    host, tab = _host()
    host.timers.clear()
    timer = host.set_timer(0.2, lambda: None, fail_stop=True)
    tab.flush_timer = timer
    tab.pending_rows = [("row",)]

    host.pipeline.cancel_result_flush(tab)  # must not raise

    assert tab.flush_timer is None
    assert tab.pending_rows == []


def test_clear_results_clears_state_resets_progress_and_refreshes() -> None:
    host, tab = _host()
    pipeline = host.pipeline
    pipeline.handle_result(_result(1), tab)
    timer = tab.flush_timer
    assert timer is not None
    label = host.widgets[f"progress-label-{tab.tab_id}"]
    gauge = host.widgets[f"attack-progress-{tab.tab_id}"]
    before_refresh = host.refresh_calls

    pipeline.clear_results()

    assert host.table.cleared == 1
    assert tab.all_results == []
    assert tab.filtered_results == []
    assert tab.pending_saves == []
    assert timer.stopped is True
    assert host.limit_notes_cleared == [tab]
    assert label.values == ["0/0"]
    assert gauge.resets == [100]
    assert host.refresh_calls == before_refresh + 1, "Clear must refresh header/buttons"


def test_results_table_returns_none_without_tab_or_on_query_error() -> None:
    host, _tab = _host()
    host.active = None
    assert host.pipeline.results_table() is None

    host2, tab = _host()

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise NoMatches("not mounted")

    host2.query_one = _boom
    assert host2.pipeline.results_table() is None
    assert tab.tab_id == "t1"


def test_rebuild_drops_queued_rows_and_paints_current_results() -> None:
    host, tab = _host()
    pipeline = host.pipeline
    pipeline.handle_result(_result(1), tab)
    timer = tab.flush_timer
    assert timer is not None

    pipeline.rebuild_table_data()

    assert tab.pending_rows == []
    assert tab.flush_timer is None
    assert timer.stopped is True
    assert len(host.paint_calls) == 1
    painted_results, painted_table, painted_tab = host.paint_calls[0]
    assert [r.request_number for r in painted_results] == [1]
    assert painted_table is host.table and painted_tab is tab


def test_queue_result_row_appends_grep_extract_and_survives_render_error(monkeypatch) -> None:
    host, tab = _host()
    tab.grep_extract_patterns = [r"tok=(\w+)"]
    result = _result(1, request_raw="GET /?tok=abc HTTP/1.1\r\nHost: t.test\r\n\r\n")

    host.pipeline.queue_result_row(result, tab)

    assert len(tab.pending_rows) == 1
    assert tab.pending_rows[0][-1] == "abc", "the Extract column value is appended"
    assert tab.pending_rows[0][0] == "1"

    def _boom(_result):  # noqa: ANN001, ANN202
        raise RuntimeError("row render failed")

    from pentool.tui.screens.intruder import screen as intruder_screen

    monkeypatch.setattr(intruder_screen, "row_from_result", _boom)
    host.pipeline.queue_result_row(_result(2), tab)

    assert len(tab.pending_rows) == 1, "a render failure must not append a broken row or raise"


def test_paint_results_sets_arrow_and_clears_empty_table() -> None:
    host, tab = _host()
    table = _Table()

    host.pipeline.paint_results([_result(1), _result(2)], table, tab)
    assert table.data is not None, (
        f"columns={RESULT_COL_NAMES!r} extract={tab.grep_extract_patterns!r} status={tab.filtered_results!r}"
    )
    assert table.data.num_rows == 2

    host.pipeline.paint_results([], table, tab)
    assert table.cleared == 1
    assert table.data is None


def test_result_at_row_matches_request_number_and_falls_back() -> None:
    host, tab = _host()
    first, second = _result(2), _result(5)
    tab.filtered_results = [first, second]

    class _CellTable:
        def __init__(self, cell) -> None:  # noqa: ANN001
            self.cell = cell

        def get_cell_at(self, _coord) -> str:  # noqa: ANN001
            if isinstance(self.cell, Exception):
                raise self.cell
            return self.cell

    assert host.pipeline.result_at_row(_CellTable("5"), 0) is second
    assert host.pipeline.result_at_row(_CellTable(ValueError("bad")), 0) is first
    assert host.pipeline.result_at_row(_CellTable("99"), 5) is None


async def test_do_load_results_uses_tab_uid_and_reverses_default_order() -> None:
    host, tab = _host()
    tab.filter_spec = FilterSpec(predicates=[FilterPredicate("status", FilterOp.EQ, "200")])
    calls: list[dict] = []

    class _Api:
        async def get_results_from_db(self, **kwargs):  # noqa: ANN003, ANN201
            calls.append(kwargs)
            return [_result(2), _result(1)]

    await host.pipeline.do_load_results(_Api())

    assert calls and calls[0]["tab_uid"] == "uid-1"
    assert calls[0]["limit"] == 100000
    assert calls[0]["desc"] is True
    assert calls[0]["filters"] is not None
    assert [r.request_number for r in tab.all_results] == [1, 2], "default order is reversed"
    assert tab.filtered_results == tab.all_results
    assert host.redraw_calls == 1


async def test_do_load_results_empty_clears_and_redraws() -> None:
    host, tab = _host()
    tab.all_results = [_result(1)]
    tab.filtered_results = [_result(1)]

    class _Api:
        async def get_results_from_db(self, **kwargs):  # noqa: ANN003, ANN201
            return []

    await host.pipeline.do_load_results(_Api(), order_by="request_number", order_dir="asc")

    assert tab.all_results == []
    assert tab.filtered_results == []
    assert host.redraw_calls == 1


def test_screen_delegates_delegate_to_the_pipeline(monkeypatch) -> None:
    """The screen keeps thin delegates (existing callers/tests use them)."""
    screen = object.__new__(IntruderScreen)
    calls: list[tuple] = []

    class _PipelineSpy:
        def handle_result(self, result, tab=None):  # noqa: ANN001
            calls.append(("handle_result", result, tab))

        def flush_results(self, tab):  # noqa: ANN001
            calls.append(("flush_results", tab))

        def cancel_result_flush(self, tab):  # noqa: ANN001
            calls.append(("cancel_result_flush", tab))

        def queue_result_row(self, result, tab):  # noqa: ANN001
            calls.append(("queue_result_row", result, tab))

        async def save_results_batch(self, results, tab):  # noqa: ANN001
            calls.append(("save_results_batch", list(results), tab))

    screen._results_pipeline = _PipelineSpy()
    tab = _IntruderTabState(tab_id="t1")
    result = _result(1)

    screen._on_result(result, tab)
    screen._queue_result_row(result, tab)
    screen._flush_results(tab)
    screen._cancel_result_flush(tab)

    assert [c[0] for c in calls] == ["handle_result", "queue_result_row", "flush_results", "cancel_result_flush"]
    assert calls[0][1] is result and calls[0][2] is tab
