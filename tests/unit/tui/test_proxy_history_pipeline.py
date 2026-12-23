"""Unit tests for the Proxy HTTP-history pipeline (ARCH-PROXY-1).

Drives `history_pipeline` through fake host objects (no Textual app): table
lookup, HistoryTab delegation, project reload, live row update/append,
filter debounce, selection/details painting and the screen's thin delegates.
"""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest
from textual.css.query import NoMatches

from pentool.tui.screens.proxy import history_pipeline as pipeline
from pentool.tui.screens.proxy.screen import ProxyScreen


class _Tab:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.rows: list[dict] = []
        self.filters = None
        self.sort = SimpleNamespace()
        self.reloads: list[tuple] = []
        self.loaded_older: list = []
        self.counters = 0
        self.invalidated = 0
        self.pending: list[tuple] = []
        self.flushes: list = []

    async def reload(self, host, filters=None, order_by=None, order_dir="desc") -> None:  # noqa: ANN001
        self.reloads.append((host, filters, order_by, order_dir))

    async def load_older(self, host) -> None:  # noqa: ANN001
        self.loaded_older.append(host)

    def update_counter(self, host) -> None:  # noqa: ANN001
        self.counters += 1

    def invalidate_arrow(self) -> None:
        self.invalidated += 1

    def add_pending(self, host, row, delay) -> None:  # noqa: ANN001
        self.pending.append((host, row, delay))

    def flush(self, host) -> None:  # noqa: ANN001
        self.flushes.append(host)


class _Timer:
    def __init__(self, delay: float, callback) -> None:  # noqa: ANN001
        self.delay = delay
        self.callback = callback
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class _Host:
    _HISTORY_VIEWS = pipeline.HISTORY_VIEWS

    def __init__(self) -> None:
        self._http = _Tab("http")
        self._ws = _Tab("ws")
        self._proxy_service = None
        self._selected_req_id = None
        self._selected_ws_req_id = None
        self._current_comment = ""
        self._rendered_entry = None
        self._pending_req_ids: dict[str, int] = {}
        self._pending_req_ids_ts: dict[str, float] = {}
        self._highlight_debounce_handle = None
        self._filter_reload_pending = False
        self._filter_reload_timer = None
        self._last_append_burst_ts = 0.0
        self._append_burst_count = 0
        self._append_debounce_fast = 0.2
        self._append_debounce_slow = 0.8
        self.workers: list[tuple[str, dict]] = []
        self.timers: list[_Timer] = []
        self.after_refresh: list[tuple] = []
        self.widgets: dict = {}
        self.table = "mounted-table"
        self.table_wait_calls: list[tuple] = []
        self.reload_table_calls: list = []
        self.reload_ws_calls: list = []
        self.load_more_calls: list = []
        self.reload_storage_calls: list = []
        self.scope_loads: list = []
        self.enforce_loads = 0
        self.cleared = 0
        self.clear_error: Exception | None = None
        self.append_http_calls: list = []
        self.append_ws_calls: list = []
        self.schedule_calls = 0
        self.debounced_ids: list = []
        self.ws_detail_ids: list = []
        self.render_calls: list = []
        self.comment_dialogs: list = []
        self.sort_calls: list = []
        self.proxy_api = object()
        self.app = SimpleNamespace(is_running=True, batch_update=lambda: "batch-ctx")

    # ── host surface used by the pipeline ────────────────────────────────────

    def query_one(self, selector: str, expect: type | None = None):  # noqa: ANN202
        if selector in self.widgets:
            return self.widgets[selector]
        raise NoMatches(f"No nodes match {selector!r}")

    async def _table_or_wait(self, selector: str, timeout: float = 2.0):  # noqa: ANN202
        self.table_wait_calls.append((selector, timeout))
        return self.table

    def _history_tab(self, kind: str):  # noqa: ANN202
        return self._http if kind == "http" else self._ws

    async def _reload_history(self, kind, filters=None, order_by=None, order_dir="desc") -> None:  # noqa: ANN001
        await pipeline.reload_history(self, kind, filters, order_by, order_dir)

    async def _reload_table(self, filters=None, order_by=None, order_dir="desc") -> None:  # noqa: ANN001
        self.reload_table_calls.append(filters)
        await pipeline.reload_table(self, filters, order_by, order_dir)

    async def _reload_ws_table(self, filters=None, order_by=None, order_dir="desc") -> None:  # noqa: ANN001
        self.reload_ws_calls.append(filters)
        await pipeline.reload_ws_table(self, filters, order_by, order_dir)

    async def _load_more_history(self, kind: str = "http") -> None:
        self.load_more_calls.append(kind)
        await pipeline.load_more_history(self, kind)

    async def _load_ws_row_details(self, row_id: int) -> None:
        self.ws_detail_ids.append(row_id)

    async def _load_row_details(self, row_id: int | None) -> None:
        self.debounced_ids.append(row_id)

    async def _reload_from_storage(self, is_new: bool = False) -> None:
        self.reload_storage_calls.append(is_new)

    async def _wait_for_row_id(self, req):  # noqa: ANN001, ANN202
        return await pipeline.wait_for_row_id(self, req)

    def _select_row(self, row_idx: int) -> None:
        pipeline.select_row(self, row_idx)

    def _select_ws_row(self, row_idx: int) -> None:
        pipeline.select_ws_row(self, row_idx)

    def _schedule_filter_reload(self) -> None:
        self.schedule_calls += 1
        pipeline.schedule_filter_reload(self)

    def _append_ws_row_to_table(self, req, row_id: int) -> None:  # noqa: ANN001
        self.append_ws_calls.append((req, row_id))
        pipeline.append_ws_row_to_table(self, req, row_id)

    def _append_row_to_table(self, req, row_id: int) -> None:  # noqa: ANN001
        self.append_http_calls.append((req, row_id))
        pipeline.append_row_to_table(self, req, row_id)

    async def _flush_filter_reload(self) -> None:
        await pipeline.flush_filter_reload(self)

    def _debounced_load(self, row_id: int | None) -> None:
        self.debounced_ids.append(row_id)

    def _render_entry_details(self, entry: dict, kind: str = "http") -> None:
        self.render_calls.append((entry, kind))

    def _comment_dialog(self, initial_comment: str | None = None) -> None:
        self.comment_dialogs.append(initial_comment)

    def _get_proxy_api(self):  # noqa: ANN202
        return self.proxy_api

    async def _load_scope_setting(self, is_new: bool = False) -> None:
        self.scope_loads.append(is_new)

    async def _load_enforce_scope_setting(self) -> None:
        self.enforce_loads += 1

    async def _do_clear_table(self) -> None:
        if self.clear_error is not None:
            raise self.clear_error
        self.cleared += 1

    def call_after_refresh(self, callback, *args) -> None:  # noqa: ANN001
        self.after_refresh.append((callback, args))

    def run_worker(self, coro, **kwargs) -> None:  # noqa: ANN001, ANN003
        self.workers.append((coro.cr_code.co_name, kwargs))
        if inspect.iscoroutine(coro):
            coro.close()

    def set_timer(self, delay: float, callback):  # noqa: ANN001, ANN202
        timer = _Timer(delay, callback)
        self.timers.append(timer)
        return timer

    def _sort_table_sql(self, event, columns, **kwargs) -> None:  # noqa: ANN001, ANN003
        self.sort_calls.append((event, columns, kwargs))


class _Service:
    def __init__(self, ready: bool = True) -> None:
        self.ready = ready
        self.reload_calls: list = []
        self.entries: dict[int, dict] = {}
        self.stored: list = []
        self.updated: list[tuple] = []
        self.responses: list[tuple] = []

    def is_storage_ready(self) -> bool:
        return self.ready

    async def reload_from_proxy(self, api) -> None:  # noqa: ANN001
        self.reload_calls.append(api)

    async def get_full_entry(self, row_id: int):  # noqa: ANN202
        return self.entries.get(row_id)

    async def store_request(self, req) -> int:  # noqa: ANN001
        self.stored.append(req)
        return 99

    async def update_request(self, row_id: int, req) -> None:  # noqa: ANN001
        self.updated.append((row_id, req))

    async def update_response(self, row_id: int, response) -> None:  # noqa: ANN001
        self.responses.append((row_id, response))


class _Request:
    def __init__(self, req_id: str = "r1", *, ws: bool = False, response=None, modified: bool = False) -> None:  # noqa: ANN001
        self.id = req_id
        self.method = "GET"
        self.url = "https://example.com/api?x=1"
        self.is_websocket = ws
        self.response = response
        self.was_modified = modified

    def get_response(self):  # noqa: ANN202
        return self.response

    def to_parsed_request(self):  # noqa: ANN202
        return SimpleNamespace(
            url=self.url,
            headers={"Host": "example.com"},
            body="",
        )


# ── table lookup and host surface ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_table_or_wait_polls_until_query_one_finds_the_table(monkeypatch) -> None:
    class _WaitHost:
        def __init__(self) -> None:
            self.calls = 0

        def query_one(self, selector: str, expect: type | None = None):  # noqa: ANN202
            self.calls += 1
            if self.calls < 2:
                raise NoMatches("not mounted yet")
            return f"table:{selector}"

    host = _WaitHost()
    assert await pipeline.table_or_wait(host, "#request-list", timeout=0.5) == "table:#request-list"
    assert host.calls == 2


@pytest.mark.asyncio
async def test_table_or_wait_times_out_loudly(monkeypatch) -> None:
    warnings: list[tuple] = []

    class _NeverHost:
        def query_one(self, selector: str, expect: type | None = None):  # noqa: ANN202
            raise NoMatches("never")

    monkeypatch.setattr(pipeline.logger, "warning", lambda msg, *args: warnings.append((msg, args)))
    assert await pipeline.table_or_wait(_NeverHost(), "#request-list", timeout=0.0) is None
    assert warnings and warnings[0][1][0] == "#request-list"


@pytest.mark.asyncio
async def test_history_table_waits_through_the_host_helper_and_now_returns_none_quietly(monkeypatch) -> None:
    host = _Host()
    assert await pipeline.history_table(host, "#request-list", timeout=1.5) == "mounted-table"
    assert host.table_wait_calls == [("#request-list", 1.5)]

    debug: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "debug", lambda msg, *args: debug.append((msg, args)))
    assert pipeline.history_table_now(host, "#missing") is None
    assert debug and debug[0][1][0] == "#missing"

    host.widgets["#request-list"] = "table-widget"
    assert pipeline.history_table_now(host, "#request-list") == "table-widget"
    assert pipeline.history_service(host) is None
    host._proxy_service = service = _Service()
    assert pipeline.history_service(host) is service
    assert pipeline.history_batch(host) == "batch-ctx"
    assert pipeline.history_tab(host, "http") is host._http
    assert pipeline.history_tab(host, "ws") is host._ws


@pytest.mark.asyncio
async def test_history_pipelines_delegate_to_the_matching_tab() -> None:
    host = _Host()
    await pipeline.reload_table(host, filters="f", order_by="host", order_dir="asc")
    await pipeline.reload_ws_table(host, filters=None, order_by="id", order_dir="desc")
    assert host._http.reloads == [(host, "f", "host", "asc")]
    assert host._ws.reloads == [(host, None, "id", "desc")]

    await pipeline.load_more_history(host, "http")
    await pipeline.load_more_ws_history(host)
    assert host._http.loaded_older == [host]
    assert host._ws.loaded_older == [host]

    pipeline.update_history_count_label(host)
    pipeline.update_ws_history_count_label(host)
    assert (host._http.counters, host._ws.counters) == (1, 1)

    pipeline.invalidate_history_arrow(host, "http")
    pipeline.invalidate_history_arrow(host, "ws")
    assert (host._http.invalidated, host._ws.invalidated) == (1, 1)


def test_scrolled_to_top_starts_older_page_worker_only_for_known_tables(monkeypatch) -> None:
    host = _Host()
    debug: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "debug", lambda msg, *args: debug.append((msg, args)))

    pipeline.on_proxy_data_table_scrolled_to_top(host, SimpleNamespace(table_id="other-table"))
    assert host.workers == []
    assert debug and debug[0][1][0] == "other-table"

    pipeline.on_proxy_data_table_scrolled_to_top(host, SimpleNamespace(table_id="request-list"))
    pipeline.on_proxy_data_table_scrolled_to_top(host, SimpleNamespace(table_id="ws-request-list"))
    assert [name for name, _kw in host.workers] == ["_load_more_history", "_load_more_history"]
    assert all(kw.get("group") == "proxy-history" for _name, kw in host.workers)


# ── project reload and clear ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_load_from_project_schedules_storage_reload() -> None:
    host = _Host()
    pipeline.load_from_project(host)
    assert host.workers == [("_reload_from_storage", {})]


@pytest.mark.asyncio
async def test_reload_from_proxy_waits_for_storage_and_reloads(monkeypatch) -> None:
    host = _Host()
    assert await pipeline.reload_from_proxy(host) is None  # no service: quiet no-op

    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        service.ready = True

    monkeypatch.setattr(pipeline.asyncio, "sleep", _fake_sleep)
    service = _Service(ready=False)
    host._proxy_service = service
    await pipeline.reload_from_proxy(host)
    assert sleeps == [0.1]
    assert service.reload_calls == [host.proxy_api]
    assert host.reload_table_calls == [None]

    errors: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "error", lambda msg, *args: errors.append((msg, args)))
    host._proxy_service = _Service(ready=False)
    await pipeline.reload_from_proxy(host)
    assert errors and "storage not ready" in str(errors[0][0])


@pytest.mark.asyncio
async def test_reload_and_reset_project_use_the_storage_reload_flags() -> None:
    host = _Host()
    await pipeline.reload_project(host, "db.sqlite")
    await pipeline.reset_for_new_project(host)
    assert host.reload_storage_calls == [False, True]


@pytest.mark.asyncio
async def test_clear_view_clears_table_panels_and_selection(monkeypatch) -> None:
    host = _Host()
    cleared: list[str] = []
    host.widgets["#req-editor"] = SimpleNamespace(clear=lambda: cleared.append("req"))
    host.widgets["#resp-viewer"] = SimpleNamespace(clear=lambda: cleared.append("resp"))
    host._selected_req_id = 7

    await pipeline.clear_view(host)

    assert host.cleared == 1
    assert cleared == ["req", "resp"]
    assert host._selected_req_id is None

    debug: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "debug", lambda msg, *args, **kw: debug.append((msg, args)))
    host.clear_error = RuntimeError("table broken")
    host.widgets.clear()
    host._selected_req_id = 9
    await pipeline.clear_view(host)
    assert host._selected_req_id is None
    assert len(debug) == 2
    assert "table not cleared" in str(debug[0][0])
    assert "detail panels not cleared" in str(debug[1][0])


@pytest.mark.asyncio
async def test_reload_from_storage_waits_reloads_tables_and_scope(monkeypatch) -> None:
    host = _Host()
    assert await pipeline.reload_from_storage(host) is None

    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        service.ready = True

    monkeypatch.setattr(pipeline.asyncio, "sleep", _fake_sleep)
    service = _Service(ready=False)
    host._proxy_service = service
    await pipeline.reload_from_storage(host, is_new=True)
    assert sleeps == [0.1]
    assert host._http.reloads and host._ws.reloads
    assert host.scope_loads == [True]
    assert host.enforce_loads == 1

    errors: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "error", lambda msg, *args: errors.append((msg, args)))
    host._proxy_service = _Service(ready=False)
    await pipeline.reload_from_storage(host)
    assert errors and "storage not ready after 6s" in str(errors[0][0])


# ── pending ids and live update pipeline ─────────────────────────────────────


def test_cleanup_pending_req_ids_removes_only_stale_entries(monkeypatch) -> None:
    host = _Host()
    now = 1000.0
    monkeypatch.setattr(pipeline, "time", SimpleNamespace(time=lambda: now))
    host._pending_req_ids = {"old": 1, "fresh": 2}
    host._pending_req_ids_ts = {"old": now - 601, "fresh": now - 599}

    pipeline.cleanup_pending_req_ids(host)

    assert host._pending_req_ids == {"fresh": 2}
    assert host._pending_req_ids_ts == {"fresh": now - 599}


@pytest.mark.asyncio
async def test_wait_for_row_id_returns_real_id_skips_sentinel_and_handles_gone(monkeypatch) -> None:
    host = _Host()
    req = _Request("r1")
    host._pending_req_ids["r1"] = 42
    assert await pipeline.wait_for_row_id(host, req) == 42

    host._pending_req_ids["r1"] = -1
    assert await pipeline.wait_for_row_id(host, _Request("missing")) is None

    calls = 0

    async def _fake_sleep(_delay: float) -> None:
        nonlocal calls
        calls += 1

    monkeypatch.setattr(pipeline.asyncio, "sleep", _fake_sleep)
    assert await pipeline.wait_for_row_id(host, req) == -1
    assert calls == 50


@pytest.mark.asyncio
async def test_update_and_reload_updates_existing_row_and_appends_when_unfiltered() -> None:
    host = _Host()
    service = _Service()
    host._proxy_service = service
    response = SimpleNamespace(status=200, body="abc")
    req = _Request("r1", response=response, modified=True)
    host._pending_req_ids["r1"] = 5

    await pipeline.update_and_reload(host, req)

    assert "r1" not in host._pending_req_ids
    assert service.updated == [(5, req)]
    assert service.responses == [(5, response)]
    assert host.append_http_calls == [(req, 5)]
    assert host.schedule_calls == 0

    assert await pipeline.update_and_reload(_Host(), req) is None  # no service: quiet no-op
    host._proxy_service = _Service(ready=False)
    await pipeline.update_and_reload(host, req)
    assert host._proxy_service.ready is False


@pytest.mark.asyncio
async def test_update_and_reload_stores_missing_row_and_routes_websocket_rows() -> None:
    host = _Host()
    service = _Service()
    host._proxy_service = service
    response = SimpleNamespace(status=200, body="abc")
    req = _Request("r2", response=response)
    await pipeline.update_and_reload(host, req)
    assert service.stored == [req], "a missing row with a response must be stored instead of dropped"
    assert host.append_http_calls == [(req, 99)]

    host = _Host()
    host._proxy_service = _Service()
    host._http.filters = "filter-spec"
    ws_req = _Request("ws1", ws=True, response=response)
    host._pending_req_ids["ws1"] = 11
    await pipeline.update_and_reload(host, ws_req)
    assert host.schedule_calls == 2, "WS filtered branch and the trailing HTTP branch both coalesce into one timer"
    assert len(host.timers) == 1
    assert host.append_ws_calls == []

    host = _Host()
    host._proxy_service = _Service()
    ws_req2 = _Request("ws2", ws=True)
    host._pending_req_ids["ws2"] = 12
    await pipeline.update_and_reload(host, ws_req2)
    assert host.append_ws_calls == [(ws_req2, 12)]

    host = _Host()
    host._proxy_service = _Service()
    ws_req3 = _Request("ws3", ws=True)
    await pipeline.update_and_reload(host, ws_req3)
    assert host.reload_ws_calls == [None], "unknown websocket row id falls back to a full WS reload"


@pytest.mark.asyncio
async def test_update_and_reload_filtered_http_schedules_reload_and_slow_path_warns(monkeypatch) -> None:
    host = _Host()
    host._proxy_service = _Service()
    host._http.filters = "filter-spec"
    req = _Request("r3")
    host._pending_req_ids["r3"] = 8
    await pipeline.update_and_reload(host, req)
    assert host.schedule_calls == 1

    host = _Host()
    host._proxy_service = _Service()
    req = _Request("r4")
    mono = iter([0.0, 0.1, 0.5])
    monkeypatch.setattr(pipeline, "time", SimpleNamespace(monotonic=lambda: next(mono)))
    warnings: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "warning", lambda msg, *args: warnings.append((msg, args)))
    await pipeline.update_and_reload(host, req)
    assert warnings and "update_and_reload slow" in str(warnings[0][0])


# ── filter debounce and row append ───────────────────────────────────────────


def test_schedule_filter_reload_coalesces_and_flush_reloads_both_tables() -> None:
    host = _Host()
    pipeline.schedule_filter_reload(host)
    pipeline.schedule_filter_reload(host)
    assert host._filter_reload_pending is True
    assert len(host.timers) == 1
    assert host.timers[0].delay == pipeline._FILTER_RELOAD_DEBOUNCE_S

    host._http.filters = "spec"
    timer = host._filter_reload_timer
    host._filter_reload_timer.callback()
    assert host.workers and host.workers[0][0] == "_flush_filter_reload"
    assert host._filter_reload_timer is timer

    asyncio.run(pipeline.flush_filter_reload(host))
    assert host._filter_reload_pending is False
    assert host.reload_table_calls == ["spec"]
    assert host.reload_ws_calls == ["spec"]

    host.reload_table_calls.clear()
    asyncio.run(pipeline.flush_filter_reload(host))
    assert host.reload_table_calls == [], "nothing pending: no extra reload"


def test_append_row_to_table_builds_row_and_adapts_burst_debounce() -> None:
    host = _Host()
    response = SimpleNamespace(status=200, body="abc")
    req = _Request("r1", response=response)
    pipeline.append_row_to_table(host, req, 7)
    host_arg, row, delay = host._http.pending[-1]
    assert host_arg is host
    assert row == {
        "id": 7,
        "host": "example.com",
        "method": "GET",
        "url": "https://example.com/api?x=1",
        "status_code": 200,
        "length": 3,
        "timestamp": row["timestamp"],
        "is_websocket": False,
    }
    assert delay == host._append_debounce_fast

    host._last_append_burst_ts = row["timestamp"]
    host._append_burst_count = 11
    pipeline.append_row_to_table(host, req, 8)
    assert host._http.pending[-1][2] == host._append_debounce_slow

    ws_host = _Host()
    ws_req = _Request("w1", ws=True, response=response)
    pipeline.append_ws_row_to_table(ws_host, ws_req, 9)
    _h, ws_row, ws_delay = ws_host._ws.pending[-1]
    assert ws_row["is_websocket"] is True
    assert ws_row["length"] == 3
    assert ws_delay == 0.15

    pipeline.flush_pending_rows(host)
    pipeline.flush_pending_ws_rows(ws_host)
    assert host._http.flushes == [host]
    assert ws_host._ws.flushes == [ws_host]


# ── selection, handlers and details ──────────────────────────────────────────


def test_select_row_debounces_details_and_ignores_same_or_stale_row() -> None:
    host = _Host()
    host._http.rows = [{"id": 1}, {"id": 2}]
    old_timer = _Timer(0.25, lambda: None)
    host._highlight_debounce_handle = old_timer

    pipeline.select_row(host, 1)
    assert host._selected_req_id == 2
    assert old_timer.stopped is True
    timer = host._highlight_debounce_handle
    assert timer is not None and timer.delay == 0.25
    timer.callback()
    assert host.debounced_ids == [2]

    pipeline.select_row(host, 1)
    pipeline.select_row(host, 99)
    assert len(host.timers) == 1, "same row and stale index must not arm another timer"


def test_select_ws_row_loads_details_immediately() -> None:
    host = _Host()
    host._ws.rows = [{"id": 3}]
    pipeline.select_ws_row(host, 0)
    assert host._selected_ws_req_id == 3
    assert host.workers == [("_load_ws_row_details", {})]
    pipeline.select_ws_row(host, 0)
    pipeline.select_ws_row(host, 5)
    assert len(host.workers) == 1


def test_data_table_handlers_route_rows_comment_clicks_and_focus(monkeypatch) -> None:
    host = _Host()
    host._http.rows = [{"id": 1}, {"id": 2, "comment": "interesting"}]
    host._ws.rows = [{"id": 4}]
    pipeline.on_data_table_row_selected(
        host, SimpleNamespace(data_table=SimpleNamespace(id="ws-request-list"), cursor_row=0)
    )
    assert host._selected_ws_req_id == 4
    assert host.workers and host.workers[0][0] == "_load_ws_row_details"
    pipeline.on_data_table_row_selected(
        host, SimpleNamespace(data_table=SimpleNamespace(id="request-list"), cursor_row=0)
    )
    assert host.timers and host.timers[-1].delay == 0.25

    pipeline.on_comment_icon_clicked(host, SimpleNamespace(row_index=1, column_index=1))
    pipeline.on_comment_icon_clicked(host, SimpleNamespace(row_index=0, column_index=1))
    pipeline.on_comment_icon_clicked(host, SimpleNamespace(row_index=1, column_index=2))
    pipeline.on_comment_icon_clicked(host, SimpleNamespace(row_index=99, column_index=1))
    assert host.comment_dialogs == ["interesting"]

    class _Table:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.focused = 0

        def focus(self) -> None:
            if self.fail:
                raise RuntimeError("focus failed")
            self.focused += 1

    table = _Table()
    pipeline.on_data_table_cell_highlighted(host, SimpleNamespace(data_table=table))
    assert table.focused == 1
    logged: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "exception", lambda msg, *args: logged.append((msg, args)))
    pipeline.on_data_table_cell_highlighted(host, SimpleNamespace(data_table=_Table(fail=True)))
    assert logged and "table not focused" in str(logged[0][0])

    host._select_row = lambda idx: (_ for _ in ()).throw(RuntimeError("route broke"))  # type: ignore[method-assign]
    logged.clear()
    pipeline.on_data_table_row_highlighted(
        host, SimpleNamespace(data_table=SimpleNamespace(id="request-list"), cursor_row=0)
    )
    assert logged and "row_highlighted crashed" in str(logged[0][0])


@pytest.mark.asyncio
async def test_debounced_load_checks_app_state_and_schedules_worker(monkeypatch) -> None:
    host = _Host()
    host.app = SimpleNamespace(is_running=False)
    pipeline.debounced_load(host, 5)
    assert host.workers == []

    class _NoApp:
        @property
        def is_running(self) -> bool:
            raise RuntimeError("unmounted")

    host.app = _NoApp()
    logged: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "exception", lambda msg, *args: logged.append((msg, args)))
    pipeline.debounced_load(host, 5)
    assert logged and "debounced load skipped" in str(logged[0][0])

    host.app = SimpleNamespace(is_running=True)
    pipeline.debounced_load(host, 5)
    assert host.workers == [("_load_row_details", {})]


@pytest.mark.asyncio
async def test_load_row_details_guards_selection_race_and_schedules_paint() -> None:
    host = _Host()
    assert await pipeline.load_row_details(host, 1) is None
    service = _Service()
    service.entries[1] = {"id": 1}
    service.entries[2] = {"id": 2}
    host._proxy_service = service
    assert await pipeline.load_row_details(host, None) is None
    assert await pipeline.load_row_details(host, 9) is None

    host._selected_req_id = 2
    await pipeline.load_row_details(host, 1)
    assert host.after_refresh == [], "stale entry must be dropped"

    host._selected_req_id = 1
    await pipeline.load_row_details(host, 1)
    callback, args = host.after_refresh[0]
    assert callback.__name__ == "_render_entry_details"
    assert args == ({"id": 1}, "http")

    host._selected_ws_req_id = 2
    await pipeline.load_ws_row_details(host, 1)
    assert len(host.after_refresh) == 1
    host._selected_ws_req_id = 1
    await pipeline.load_ws_row_details(host, 1)
    assert host.after_refresh[-1][1] == ({"id": 1}, "ws")


def test_header_selected_sorts_the_matching_tab_with_its_own_state() -> None:
    host = _Host()
    event = SimpleNamespace(data_table=SimpleNamespace(id="ws-request-list"))
    pipeline.on_data_table_header_selected(host, event)
    assert host.sort_calls
    _event, columns, kwargs = host.sort_calls[-1]
    assert columns == ["ID", "Host", "Method", "URL", "Status", "Size", "Time"]
    assert kwargs["order_by_map"]["URL"] == "url"
    assert kwargs["state"] is host._ws.sort

    captured: list[tuple] = []

    async def _reload(host_arg, filters, order_by, order_dir) -> None:  # noqa: ANN001
        captured.append((host_arg, filters, order_by, order_dir))

    host._ws.reload = _reload  # type: ignore[method-assign]
    host._ws.filters = "spec"
    coro = kwargs["reload_cb"]("url", "asc")
    asyncio.run(coro)
    assert captured and captured[-1] == (host, "spec", "url", "asc")


def test_filter_changed_handlers_store_spec_and_start_reload_worker() -> None:
    host = _Host()
    spec = SimpleNamespace(is_empty=False)
    pipeline.on_http_filter_changed(host, SimpleNamespace(spec=spec))
    assert host._http.filters is spec
    assert host.workers and host.workers[-1][0] == "_reload_table"

    pipeline.on_http_filter_changed(host, SimpleNamespace(spec=SimpleNamespace(is_empty=True)))
    assert host._http.filters is None
    assert host.workers[-1][0] == "_reload_table"

    ws_spec = SimpleNamespace(is_empty=False)
    pipeline.on_ws_filter_changed(host, SimpleNamespace(spec=ws_spec))
    assert host._ws.filters is ws_spec
    assert host.workers[-1][0] == "_reload_ws_table"


class _Recorder:
    def __init__(self, selector: str, calls: list[tuple[str, str]]) -> None:
        self.selector = selector
        self.calls = calls

    def load_raw_http(self, raw: str) -> None:
        self.calls.append((self.selector, raw))

    def load(self, request, response=None) -> None:  # noqa: ANN001
        self.calls.append((self.selector, "inspector"))


def _entry(entry_id: int = 1, comment: str = "") -> dict:
    return {
        "id": entry_id,
        "method": "GET",
        "url": f"http://example.com/{entry_id}",
        "request_headers": {"Host": "example.com"},
        "request_body": "",
        "status_code": 200,
        "response_headers": {"Content-Type": "text/html"},
        "response_body": "<html>ok</html>",
        "comment": comment,
    }


def test_render_entry_details_paints_http_and_ws_panes_with_race_guard() -> None:
    host = _Host()
    calls: list[tuple[str, str]] = []
    host.query_one = lambda selector, cls=None: _Recorder(selector, calls)  # type: ignore[method-assign]
    host._selected_entry_id = lambda kind: pipeline.selected_entry_id(host, kind)  # type: ignore[method-assign]

    pipeline.render_entry_details(host, _entry(1, "note"), "http")
    assert [selector for selector, _ in calls] == ["#req-editor", "#resp-viewer", "#inspector-panel"]
    assert host._rendered_entry == _entry(1, "note")
    assert host._current_comment == "note"

    calls.clear()
    pipeline.render_entry_details(host, _entry(1), "ws")
    assert [selector for selector, _ in calls] == ["#ws-req-editor", "#ws-resp-viewer"]

    host._selected_req_id = 2
    calls.clear()
    pipeline.render_entry_details(host, _entry(1), "http")
    assert calls == [], "a stale entry must not overwrite the selected row"


def test_render_entry_details_no_response_and_query_failures_are_logged(monkeypatch) -> None:
    host = _Host()
    calls: list[tuple[str, str]] = []
    host.query_one = lambda selector, cls=None: _Recorder(selector, calls)  # type: ignore[method-assign]
    host._selected_entry_id = lambda kind: None  # type: ignore[method-assign]
    entry = _entry()
    entry["status_code"] = None

    pipeline.render_entry_details(host, entry, "http")
    assert [raw for selector, raw in calls if selector == "#resp-viewer"] == ["(no response)"]

    warnings: list[tuple] = []
    monkeypatch.setattr(pipeline.logger, "warning", lambda msg, *args, **kw: warnings.append((msg, args)))
    host.query_one = lambda selector, cls=None: (_ for _ in ()).throw(RuntimeError("not mounted"))  # type: ignore[method-assign]
    pipeline.render_entry_details(host, _entry(1), "http")
    assert len(warnings) == 3


def test_selected_entry_id_and_screen_delegates(monkeypatch) -> None:
    host = _Host()
    host._selected_req_id = 1
    host._selected_ws_req_id = 2
    assert pipeline.selected_entry_id(host, "http") == 1
    assert pipeline.selected_entry_id(host, "ws") == 2
    assert ProxyScreen._HISTORY_VIEWS is pipeline.HISTORY_VIEWS
    assert ProxyScreen._DETAIL_PANES is pipeline.DETAIL_PANES

    calls: list[tuple] = []

    async def _reload_table(app, filters=None, order_by=None, order_dir="desc") -> None:
        calls.append(("reload_table", app, filters, order_by, order_dir))

    monkeypatch.setattr(pipeline, "reload_table", _reload_table)
    screen = object.__new__(ProxyScreen)
    screen._proxy_service = None
    screen._http = "http-tab"
    screen._ws = "ws-tab"
    screen._selected_req_id = 1
    screen._selected_ws_req_id = 2
    asyncio.run(ProxyScreen._reload_table(screen, "f", "host", "asc"))
    assert calls == [("reload_table", screen, "f", "host", "asc")]
    assert ProxyScreen.history_service(screen) is None
    assert ProxyScreen._history_tab(screen, "http") == "http-tab"
    assert ProxyScreen._selected_entry_id(screen, "http") == 1
    assert ProxyScreen._selected_entry_id(screen, "ws") == 2
