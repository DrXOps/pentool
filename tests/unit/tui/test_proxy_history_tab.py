"""HistoryTab: one object per history table — rows, paging, counter, snapshot.

Before step 6.2 the Proxy screen kept a field pair for every piece of history state
(`_rows_cache`/`_ws_rows_cache`, `_history_total`/`_ws_history_total`, …) and two
copies of every pipeline. The copies drifted three times, which is why the tests
below exist: they pin the behaviour of the one implementation instead.

`HistoryTab` is Textual-free, so these are plain unit tests with a fake host — no
app, no pilot, no mounted widgets.
"""

from __future__ import annotations

from contextlib import nullcontext

from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
from pentool.tui.screens.proxy.history_tab import PAGE_SIZE, ROWS_CACHE_MAX, TRIM_CHUNK, HistoryTab
from pentool.tui.screens.proxy.screen import ProxyScreen


class _Service:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.totals = 400
        self.page = [{"id": 2, "host": "b"}, {"id": 1, "host": "a"}]  # storage order: newest first

    def is_storage_ready(self) -> bool:
        return True

    async def count_history(self, filters=None) -> int:  # noqa: ANN001 - storage API
        self.calls.append({"count": filters})
        return self.totals

    async def get_history(self, **kwargs) -> list[dict]:  # noqa: ANN003 - storage API
        self.calls.append(kwargs)
        return list(self.page)


class _Label:
    def __init__(self) -> None:
        self.text = ""

    def update(self, text: str) -> None:
        self.text = text


class _Table:
    def __init__(self) -> None:
        self.rows = 0
        self.cursor: int | None = None
        self.scroll_y = 0
        self.scrolls: list[int] = []
        self.tail_scrolls = 0
        self.added: list[tuple] = []
        #: How many times the whole table was repainted from a fresh Arrow table.
        self.paints = 0
        self._require_update_dimensions = False

    def set_data(self, arrow) -> None:  # noqa: ANN001 - Textual API
        self.paints += 1
        self.rows = arrow.num_rows

    def add_rows(self, records) -> None:  # noqa: ANN001 - Textual API
        self.added.extend(records)
        self.rows += len(records)

    def move_cursor(self, row: int) -> None:
        self.cursor = row

    def scroll_to(self, *, y: int, animate: bool) -> None:
        self.scroll_y = y
        self.scrolls.append(y)

    def scroll_end(self, animate: bool) -> None:
        self.tail_scrolls += 1

    def _clear_caches(self) -> None:
        pass

    def refresh(self) -> None:
        pass


class _Host:
    """The history host a screen provides (see `history_tab.HistoryHost`)."""

    def __init__(self, service: _Service, table: _Table) -> None:
        self.service = service
        self.table = table
        self.labels: dict[str, _Label] = {}
        self.timers: list[tuple[float, object]] = []
        self.batches = 0

    def history_service(self):  # noqa: ANN201 - duck-typed service
        return self.service

    async def history_table(self, selector: str, timeout: float = 2.0):  # noqa: ANN201
        return self.table

    def history_table_now(self, selector: str):  # noqa: ANN201
        return self.table

    def history_batch(self):
        self.batches += 1
        return nullcontext()

    def query_one(self, selector: str, expect: type | None = None) -> _Label:
        return self.labels.setdefault(selector, _Label())

    def set_timer(self, delay: float, callback) -> object:  # noqa: ANN001
        marker = object()
        self.timers.append((delay, callback))
        return marker


def _tab(kind: str = "http", host: _Host | None = None) -> tuple[HistoryTab, _Host, _Service, _Table]:
    service = _Service()
    table = _Table()
    host = host or _Host(service, table)
    tab = HistoryTab(kind, ProxyScreen._HISTORY_VIEWS[kind])
    return tab, host, service, table


# ── newest page ───────────────────────────────────────────────────────────────


async def test_http_reverses_the_page_and_sits_on_the_last_row() -> None:
    tab, host, _service, table = _tab("http")

    await tab.reload(host)

    assert [row["id"] for row in tab.rows] == [1, 2], "HTTP показывает страницу как хвост лога"
    assert table.cursor == 1
    assert host.labels["#history-count"].text, "счётчик HTTP не обновился"


async def test_ws_keeps_storage_order_and_the_first_row() -> None:
    tab, host, _service, table = _tab("ws")

    await tab.reload(host)

    assert [row["id"] for row in tab.rows] == [2, 1]
    assert table.cursor == 0
    assert host.labels["#ws-history-count"].text, "счётчик WS не обновился"


async def test_ws_adds_the_websocket_predicate_only_when_no_filters_given() -> None:
    tab, host, service, _table = _tab("ws")

    await tab.reload(host)

    count_call = next(call for call in service.calls if "count" in call)
    assert [p.field for p in count_call["count"].predicates] == ["is_websocket"]


async def test_ws_keeps_explicit_filters_untouched() -> None:
    tab, host, service, _table = _tab("ws")
    spec = FilterSpec(predicates=[FilterPredicate("host", FilterOp.EQ, "example.com")])

    await tab.reload(host, spec)

    count_call = next(call for call in service.calls if "count" in call)
    assert [p.field for p in count_call["count"].predicates] == ["host"]
    assert tab.filters is spec


async def test_both_kinds_record_their_own_paging_offset() -> None:
    http_tab, http_host, _s1, _t1 = _tab("http")
    ws_tab, ws_host, _s2, _t2 = _tab("ws")

    await http_tab.reload(http_host)
    await ws_tab.reload(ws_host)

    assert (http_tab.total, http_tab.oldest_offset) == (400, 398)
    assert (ws_tab.total, ws_tab.oldest_offset) == (400, 398)
    assert http_tab.rows is not ws_tab.rows


async def test_http_paints_inside_one_batch_and_ws_does_not() -> None:
    http_tab, http_host, _s, _t = _tab("http")
    ws_tab, ws_host, _s2, _t2 = _tab("ws")

    await http_tab.reload(http_host)
    await ws_tab.reload(ws_host)

    assert http_host.batches == 1
    assert ws_host.batches == 0


# ── older page ────────────────────────────────────────────────────────────────


async def test_http_prepends_an_older_page_and_keeps_the_view_anchored() -> None:
    tab, host, service, table = _tab("http")
    tab.rows = [{"id": 400, "host": "z"}, {"id": 399, "host": "y"}]
    tab.total = 400
    tab.oldest_offset = 398

    await tab.load_older(host)

    assert [row["id"] for row in tab.rows] == [1, 2, 400, 399]
    assert service.calls[-1]["offset"] == 98
    assert service.calls[-1]["limit"] == PAGE_SIZE
    assert tab.oldest_offset == 98
    assert table.scrolls == [2], "вид не сдвинулся на число добавленных сверху строк"
    assert host.labels["#history-count"].text


async def test_ws_loads_through_the_same_pipeline_with_its_own_state() -> None:
    tab, host, _service, table = _tab("ws")
    tab.rows = [{"id": 400, "host": "z"}]
    tab.total = 400
    tab.oldest_offset = 399

    await tab.load_older(host)

    assert [row["id"] for row in tab.rows] == [1, 2, 400]
    assert tab.oldest_offset == 99
    assert table.scrolls == [2]
    assert host.labels["#ws-history-count"].text


async def test_only_the_ws_view_adds_the_websocket_predicate_to_older_pages() -> None:
    http_tab, http_host, http_service, _t = _tab("http")
    ws_tab, ws_host, ws_service, _t2 = _tab("ws")
    for tab in (http_tab, ws_tab):
        tab.oldest_offset = 100

    await http_tab.load_older(http_host)
    await ws_tab.load_older(ws_host)

    assert http_service.calls[-1]["filters"] is None
    assert [p.field for p in ws_service.calls[-1]["filters"].predicates] == ["is_websocket"]


async def test_explicit_ws_filters_are_passed_through_to_older_pages() -> None:
    tab, host, service, _table = _tab("ws")
    tab.oldest_offset = 100
    spec = FilterSpec(predicates=[FilterPredicate("host", FilterOp.EQ, "example.com")])
    tab.filters = spec

    await tab.load_older(host)

    assert service.calls[-1]["filters"] is spec


async def test_nothing_is_loaded_when_every_row_is_already_shown() -> None:
    tab, host, service, table = _tab("http")
    tab.oldest_offset = 0

    await tab.load_older(host)

    assert service.calls == [], "запрос в хранилище без единой недогруженной строки"
    assert table.scrolls == []


async def test_a_second_call_while_loading_is_ignored() -> None:
    tab, host, service, _table = _tab("http")
    tab.oldest_offset = 100
    tab.loading_more = True

    await tab.load_older(host)

    assert service.calls == []
    assert tab.loading_more is True, "флаг чужого вызова не должен сбрасываться"


# ── the Arrow snapshot ────────────────────────────────────────────────────────


async def test_a_reload_leaves_the_snapshot_and_a_prepend_uses_it() -> None:
    tab, host, _service, table = _tab("http")

    await tab.reload(host)
    assert tab.arrow is not None, "перезагрузка не оставила снимок для догрузки"
    painted = table.rows

    tab.oldest_offset = 398
    await tab.load_older(host)

    assert tab.arrow is not None
    assert table.rows == len(tab.rows) + 0, "таблица расходится с кэшем после склейки"
    assert table.rows >= painted


async def test_appended_rows_invalidate_the_snapshot() -> None:
    """A stale snapshot would make the next prepend drop the live rows."""
    tab, host, _service, _table = _tab("http")
    tab.arrow = object()

    tab.add_pending(host, {"id": 401, "host": "live"}, delay=0.1)
    assert host.timers, "живая строка не поставила таймер отложенной вставки"
    tab.flush(host)

    assert tab.arrow is None
    assert [row["id"] for row in tab.rows] == [401]


async def test_the_trim_drops_a_chunk_and_marks_rows_as_fetchable_again() -> None:
    """Trimming happens in chunks, not per live flush.

    A single row per flush meant a full table repaint per live batch — 187 ms measured at
    the cap (28 ms Arrow + 159 ms repaint), several times a second under traffic.
    """
    tab, host, _service, _table = _tab("http")
    tab.rows = [{"id": i, "host": "x"} for i in range(ROWS_CACHE_MAX + TRIM_CHUNK)]

    tab.add_pending(host, {"id": 5000, "host": "live"}, delay=0.1)
    tab.flush(host)

    assert len(tab.rows) == ROWS_CACHE_MAX, "кэш подрезан не до предела"
    assert tab.oldest_offset == TRIM_CHUNK + 1, "подрезанные строки не стали доступны для догрузки"
    assert tab.rows[-1]["id"] == 5000, "живая строка потерялась при подрезке"


async def test_appends_below_the_chunk_do_not_repaint_the_table() -> None:
    """The point of the chunk: a live batch only calls `add_rows`, never `set_data`."""
    tab, host, _service, table = _tab("http")
    tab.rows = [{"id": i, "host": "x"} for i in range(ROWS_CACHE_MAX)]

    for offset in range(10):
        tab.add_pending(host, {"id": 9000 + offset, "host": "live"}, delay=0.1)
        tab.flush(host)

    assert len(tab.rows) == ROWS_CACHE_MAX + 10, "строки должны копиться до порога пачки"
    assert table.paints == 0, "таблица перерисована на живом трафике раньше порога"
    assert tab.oldest_offset == 0


async def test_two_tables_have_independent_sort_state() -> None:
    http_tab, _h, _s, _t = _tab("http")
    ws_tab, _h2, _s2, _t2 = _tab("ws")

    http_tab.sort.col = 3
    http_tab.sort.reverse = True

    assert ws_tab.sort.col is None
    assert ws_tab.sort.reverse is False
