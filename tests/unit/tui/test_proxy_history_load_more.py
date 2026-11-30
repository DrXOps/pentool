"""HTTP and WS history load older pages through one pipeline (step 6.1).

`_load_more_history` and `_load_more_ws_history` were the last two copies of the
history pipeline: same page window, same prepend, same scroll re-anchoring, and
the same drift the newer-page copies had — only the WS copy added the
`is_websocket` predicate, only the HTTP copy repainted a counter inside a
try/except that swallowed a missing table. Step 6.5 made the newest-page
pipeline one method with `_HISTORY_VIEWS` as its data; this file pins the same
for the older-page one, plus the snapshot rule that makes the prepend cheap:

* the Arrow snapshot is taken by a reload and consumed by the next prepend;
* anything that appends rows to the table invalidates it, because prepending to
  a snapshot that no longer matches the table would drop the live rows.
"""

from __future__ import annotations

import types
from contextlib import nullcontext

from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
from pentool.tui.screens.proxy.screen import ProxyScreen


class _Service:
    def __init__(self, page: list[dict] | None = None) -> None:
        self.calls: list[dict] = []
        self.page = [{"id": 2, "host": "b"}, {"id": 1, "host": "a"}] if page is None else page

    def is_storage_ready(self) -> bool:
        return True

    async def count_history(self, filters=None) -> int:  # noqa: ANN001 - storage API
        return 400

    async def get_history(self, **kwargs) -> list[dict]:  # noqa: ANN003 - storage API
        self.calls.append(kwargs)
        return list(self.page)


class _Table:
    def __init__(self) -> None:
        self.rows = 0
        self.scroll_y = 0
        self.scrolls: list[int] = []

    def set_data(self, arrow) -> None:  # noqa: ANN001 - Textual API
        self.rows = arrow.num_rows

    def scroll_to(self, *, y: int, animate: bool) -> None:
        self.scroll_y = y
        self.scrolls.append(y)

    def move_cursor(self, row: int) -> None:
        pass

    def _clear_caches(self) -> None:
        pass

    def refresh(self) -> None:
        pass


class _Counter:
    def __init__(self) -> None:
        self.updates: list[dict] = []

    def update(self, _query, shown: int, total: int, *, more_available: bool) -> None:  # noqa: ANN001
        self.updates.append({"shown": shown, "total": total, "more": more_available})


def _screen(monkeypatch, *, page: list[dict] | None = None) -> tuple[ProxyScreen, _Service, _Table]:
    screen = object.__new__(ProxyScreen)
    fake_app = types.SimpleNamespace(batch_update=lambda: nullcontext())
    monkeypatch.setattr(ProxyScreen, "app", property(lambda _self: fake_app), raising=False)
    service = _Service(page)
    table = _Table()
    screen._proxy_service = service  # type: ignore[assignment]
    # Both views' state, as __init__ would have left it after one reload: a full
    # storage page is shown, older rows remain above it.
    screen._rows_cache = [{"id": 400, "host": "z"}, {"id": 399, "host": "y"}]
    screen._history_total = 400
    screen._history_oldest_offset = 398
    screen._current_filters = None
    screen._rows_arrow = None
    screen._history_loading_more = False
    screen._ws_rows_cache = [{"id": 400, "host": "z"}]
    screen._ws_history_total = 400
    screen._ws_history_oldest_offset = 399
    screen._ws_current_filters = None
    screen._ws_rows_arrow = None
    screen._ws_history_loading_more = False
    screen._ROWS_CACHE_MAX = 1200
    screen._history_counter = _Counter()  # type: ignore[assignment]
    screen._ws_history_counter = _Counter()  # type: ignore[assignment]
    screen.query_one = lambda *a, **k: None  # type: ignore[method-assign]

    async def _table_or_wait(_selector: str, timeout: float = 0.5):
        return table

    screen._table_or_wait = _table_or_wait  # type: ignore[method-assign]
    return screen, service, table


async def test_http_prepends_an_older_page_and_keeps_the_view_anchored(monkeypatch) -> None:
    screen, service, table = _screen(monkeypatch)

    await screen._load_more_history()

    assert [row["id"] for row in screen._rows_cache] == [1, 2, 400, 399]
    assert service.calls[-1]["offset"] == 98
    assert service.calls[-1]["limit"] == 300
    assert screen._history_oldest_offset == 98
    assert table.scrolls == [2], "вид не сдвинулся на число добавленных сверху строк"
    assert screen._history_counter.updates, "счётчик HTTP не обновился"


async def test_ws_loads_through_the_same_pipeline_with_its_own_state(monkeypatch) -> None:
    screen, _service, table = _screen(monkeypatch)

    await screen._load_more_ws_history()

    assert [row["id"] for row in screen._ws_rows_cache] == [1, 2, 400]
    assert screen._ws_history_oldest_offset == 99
    assert table.scrolls == [2]
    assert screen._ws_history_counter.updates, "счётчик WS не обновился"
    assert screen._rows_cache == [{"id": 400, "host": "z"}, {"id": 399, "host": "y"}], "WS-догрузка тронула кэш HTTP"


async def test_only_the_ws_view_adds_the_websocket_predicate(monkeypatch) -> None:
    screen, service, _table = _screen(monkeypatch)

    await screen._load_more_history("http")
    http_filters = service.calls[-1]["filters"]
    await screen._load_more_ws_history()
    ws_filters = service.calls[-1]["filters"]

    assert http_filters is None
    assert [p.field for p in ws_filters.predicates] == ["is_websocket"]


async def test_explicit_ws_filters_are_passed_through(monkeypatch) -> None:
    screen, service, _table = _screen(monkeypatch)
    spec = FilterSpec(predicates=[FilterPredicate("host", FilterOp.EQ, "example.com")])
    screen._ws_current_filters = spec

    await screen._load_more_ws_history()

    assert service.calls[-1]["filters"] is spec


async def test_nothing_is_loaded_when_every_row_is_already_shown(monkeypatch) -> None:
    screen, service, table = _screen(monkeypatch)
    screen._history_oldest_offset = 0
    screen._ws_history_oldest_offset = 0

    await screen._load_more_history()
    await screen._load_more_ws_history()

    assert service.calls == [], "запрос в хранилище без единой недогруженной строки"
    assert table.scrolls == []


async def test_a_second_call_while_loading_is_ignored(monkeypatch) -> None:
    screen, service, _table = _screen(monkeypatch)
    screen._history_loading_more = True

    await screen._load_more_history()

    assert service.calls == []


async def test_prepend_uses_the_snapshot_and_a_reload_renews_it(monkeypatch) -> None:
    """The cheap path (page + concat) needs a snapshot; a reload has to leave one."""
    screen, _service, table = _screen(monkeypatch)

    await screen._reload_history("http")
    assert screen._rows_arrow is not None, "перезагрузка не оставила снимок для догрузки"

    await screen._load_more_history()
    assert screen._rows_arrow is not None
    assert table.rows == len(screen._rows_cache)


async def test_appended_rows_invalidate_the_snapshot(monkeypatch) -> None:
    """A stale snapshot would make the next prepend drop the live rows."""
    screen, _service, _table = _screen(monkeypatch)
    screen._rows_arrow = object()
    screen._ws_rows_arrow = object()
    screen._pending_append_rows = [{"id": 401, "host": "live"}]
    screen._pending_ws_append_rows = [{"id": 402, "host": "live"}]
    screen._debounce_timer = None
    screen._ws_debounce_timer = None

    screen._flush_pending_rows()
    screen._flush_pending_ws_rows()

    assert screen._rows_arrow is None
    assert screen._ws_rows_arrow is None
