"""HTTP and WS history load through one pipeline (step 6.5 of TUI unification).

The two reload methods were copies and drifted: HTTP reversed the storage page (log-tail view)
and moved the cursor to the last row, WS kept storage order and sat on the first row, and only
WS added the `is_websocket` predicate. Those differences are data in `_HISTORY_VIEWS`; the
pipeline is one method. The tests pin each difference, so the next edit cannot quietly align
them back into two copies.
"""

from __future__ import annotations

import types
from contextlib import nullcontext

from pentool.tui.screens.proxy.screen import ProxyScreen


class _Service:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def is_storage_ready(self) -> bool:
        return True

    async def count_history(self, filters=None) -> int:
        self.calls.append({"count": filters})
        return 2

    async def get_history(self, **kwargs) -> list[dict]:
        self.calls.append(kwargs)
        return [{"id": 2, "host": "b"}, {"id": 1, "host": "a"}]  # storage order: newest first


class _Table:
    def __init__(self) -> None:
        self.rows: list = []
        self.cursor: int | None = None
        self.refreshed = 0
        self._require_update_dimensions = False

    def set_data(self, arrow) -> None:  # noqa: ANN001 - Textual API
        self.rows = list(range(arrow.num_rows))

    def _clear_caches(self) -> None:
        pass

    def refresh(self) -> None:
        self.refreshed += 1

    def move_cursor(self, row: int) -> None:
        self.cursor = row


class _Counter:
    def __init__(self) -> None:
        self.updates: list[dict] = []

    def update(self, _query, shown: int, total: int, *, more_available: bool) -> None:
        self.updates.append({"shown": shown, "total": total, "more": more_available})


def _screen(monkeypatch) -> tuple[ProxyScreen, _Service, _Table]:
    screen = object.__new__(ProxyScreen)
    fake_app = types.SimpleNamespace(batch_update=lambda: nullcontext())
    monkeypatch.setattr(ProxyScreen, "app", property(lambda _self: fake_app), raising=False)
    service = _Service()
    table = _Table()
    screen._proxy_service = service  # type: ignore[assignment]
    screen._rows_cache = []
    screen._history_total = 0
    screen._history_oldest_offset = 0
    screen._current_filters = None
    screen._ws_rows_cache = []
    screen._ws_history_total = 0
    screen._ws_history_oldest_offset = 0
    screen._ws_current_filters = None
    screen._history_counter = _Counter()  # type: ignore[assignment]
    screen._ws_history_counter = _Counter()  # type: ignore[assignment]
    screen.query_one = lambda *a, **k: None  # type: ignore[method-assign]

    async def _table_or_wait(_selector: str):
        return table

    screen._table_or_wait = _table_or_wait  # type: ignore[method-assign]
    return screen, service, table


async def test_http_reverses_the_page_and_sits_on_the_last_row(monkeypatch) -> None:
    screen, _service, table = _screen(monkeypatch)

    await screen._reload_history("http")

    assert [row["id"] for row in screen._rows_cache] == [1, 2], "HTTP показывает страницу как хвост лога"
    assert table.cursor == 1
    assert screen._history_counter.updates, "счётчик HTTP не обновился"


async def test_ws_keeps_storage_order_and_the_first_row(monkeypatch) -> None:
    screen, _service, table = _screen(monkeypatch)

    await screen._reload_history("ws")

    assert [row["id"] for row in screen._ws_rows_cache] == [2, 1]
    assert table.cursor == 0
    assert screen._ws_history_counter.updates, "счётчик WS не обновился"


async def test_ws_adds_the_websocket_predicate_only_when_no_filters_given(monkeypatch) -> None:
    screen, service, _table = _screen(monkeypatch)

    await screen._reload_history("ws")

    count_call = next(call for call in service.calls if "count" in call)
    predicates = count_call["count"].predicates
    assert [p.field for p in predicates] == ["is_websocket"]


async def test_ws_keeps_explicit_filters_untouched(monkeypatch) -> None:
    from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec

    screen, service, _table = _screen(monkeypatch)
    spec = FilterSpec(predicates=[FilterPredicate("host", FilterOp.EQ, "example.com")])

    await screen._reload_history("ws", spec)

    count_call = next(call for call in service.calls if "count" in call)
    assert [p.field for p in count_call["count"].predicates] == ["host"]
    assert screen._ws_current_filters is spec


async def test_both_kinds_record_their_own_paging_offset(monkeypatch) -> None:
    screen, _service, _table = _screen(monkeypatch)

    await screen._reload_history("http")
    assert screen._history_total == 2
    assert screen._history_oldest_offset == 0

    await screen._reload_history("ws")
    assert screen._ws_history_total == 2
    assert screen._ws_history_oldest_offset == 0
