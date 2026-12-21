"""One history table's state and pipeline — HTTP and WS share this object.

HTTP History and WS History were two copies of everything that is not a widget:
the row cache, the total, the paging offset, the filter spec, the Arrow snapshot
of what the table currently shows, the re-entry flag of the older-page loader,
the debounced buffer of live rows, the counter and the sort state. The copies
drifted three times (the counter, the older-page pipeline, the Arrow snapshot),
and every fix had to be written twice.

`_HISTORY_VIEWS` still says what *differs* between the two tables — selector,
storage order, batching, the `is_websocket` predicate, the counter label. That
difference is data. Everything else lives here, once.

Textual-free by design, like `screen_lifecycle.LazyScreenManager`: the screen
passes itself as the host and the object reaches the widget tree only through
`history_table` / `history_table_now` / `history_batch` / `query_one` /
`set_timer`. That is what makes the paging arithmetic and the snapshot rule
testable without an app.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol

from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
from pentool.core.logging import get_logger
from pentool.tui.screens.proxy.history_view import HistoryCounter, merge_older, page_window
from pentool.tui.widgets.data_table_mixins import SortState
from pentool.tui.widgets.proxy_helpers import row_to_record, rows_to_arrow

logger = get_logger(__name__)

#: One scroll-up loads one page; the tables are capped on purpose (a widget with
#: 200k rows costs more per frame than it is worth).
PAGE_SIZE = 300

#: Cap on the in-memory rows. Dropped rows become fetchable again through
#: `oldest_offset`, so scrolling up re-reads them instead of leaking memory.
ROWS_CACHE_MAX = 1200

#: Rows dropped at once when the cache overflows.
#:
#: Trimming a single row per flush meant a **full table repaint per live batch**: measured
#: 187 ms at the cap (28 ms to convert the cache to Arrow, 159 ms for the table to take it
#: and draw a frame). Under traffic that is several stutters a second. Dropping a quarter of
#: the cap at a time turns it into one repaint per 300 rows, and memory stays bounded by
#: `ROWS_CACHE_MAX + TRIM_CHUNK`.
TRIM_CHUNK = ROWS_CACHE_MAX // 4

#: How long the older-page loader waits for its table. It is normally mounted
#: (it reported the scroll), so the wait only covers a tab switch in between.
TABLE_TIMEOUT = 0.5


class HistoryHost(Protocol):
    """What a `HistoryTab` needs from its screen."""

    def history_service(self) -> Any:
        """The `ProxyService` (or None while storage is not ready)."""

    async def history_table(self, selector: str, timeout: float = 2.0) -> Any | None:
        """The mounted table, waiting up to *timeout*; None when it never appears."""

    def history_table_now(self, selector: str) -> Any | None:
        """The mounted table right now, or None — never raises, never waits."""

    def history_batch(self) -> Any:
        """Context manager that paints a group of changes in one layout pass."""

    def query_one(self, selector: str, expect: type | None = None) -> Any:
        """Widget lookup for the counter label."""

    def set_timer(self, delay: float, callback: Any) -> Any:
        """Debounce timer for live rows."""


class HistoryTab:
    """Rows, paging, counter and sort state of one history table."""

    def __init__(self, kind: str, view: Mapping[str, Any]) -> None:
        self.kind = kind
        #: Differences between the tables — see `ProxyScreen._HISTORY_VIEWS`.
        self.view = view
        self.rows: list[dict] = []
        self.total = 0
        #: How many older rows exist above `rows` (0 means "everything is shown").
        self.oldest_offset = 0
        #: The filter the user set on this table (`None` — no filter).
        self.filters: FilterSpec | None = None
        #: The filter the cached rows were loaded under. The screen updates
        #: `filters` *before* it starts the reload worker, so the filter a query
        #: replaces can only be told apart from the one `reload` was handed here.
        self._cache_filters: FilterSpec | None = None
        #: Arrow snapshot of the table as last painted; `None` after any append.
        self.arrow: Any = None
        self.loading_more = False
        self.sort = SortState()
        #: Live rows waiting for the debounced flush, and its timer handle.
        self.pending: list[dict] = []
        self.debounce: Any = None
        self.counter = HistoryCounter(str(view["count_id"]), str(view["log_name"]))

    # ── identity ───────────────────────────────────────────────────────────────

    @property
    def log_name(self) -> str:
        """Name used in every log line about this table."""
        return str(self.view["log_name"])

    @property
    def selector(self) -> str:
        """CSS selector of the widget."""
        return str(self.view["table_id"])

    def query_filters(self, filters: FilterSpec | None = None) -> FilterSpec | None:
        """Filters as they go to storage.

        WS History is "the websocket rows of the same history": with no filter of
        their own it adds the `is_websocket` predicate. Explicit filters pass
        through untouched — the user asked for exactly those rows.
        """
        if self.view["only_websocket"] and not (filters and not filters.is_empty):
            return FilterSpec(predicates=[FilterPredicate("is_websocket", FilterOp.EQ, True)])
        return filters

    # ── newest page ────────────────────────────────────────────────────────────

    def _cache_only_rows(self, db_rows: list[dict], filters: FilterSpec | None) -> list[dict]:
        """Rows the cache holds that the newest DB page does not contain.

        A row that arrived while the proxy daemon was down lives only in the cache:
        it never reached SQLite, so `get_history` cannot return it. Replacing the
        cache with the DB page alone dropped that visible row on every reload — the
        user saw a row vanish just because they clicked a column header.

        Rows already in the DB page are skipped (matched by `id`), so a reload never
        duplicates a row. Kept only when the reload asks the question the cache
        answered (same filters): a new filter is a legitimate reason to drop rows,
        and re-appending rows that do not match it would make the filter look broken.
        """
        if not self.rows or self._cache_filters != filters:
            return []
        db_ids = {row.get("id") for row in db_rows}
        return [row for row in self.rows if row.get("id") not in db_ids]

    async def reload(
        self,
        host: HistoryHost,
        filters: FilterSpec | None = None,
        order_by: str | None = None,
        order_dir: str = "desc",
    ) -> None:
        """Load the newest page from storage and paint the table.

        Storage returns newest-first; HTTP History shows the page as a log tail
        (oldest at the top, newest at the bottom), WS History keeps storage order.
        Older rows are the business of `load_older`.
        """
        service = host.history_service()
        if service is None or not service.is_storage_ready():
            return
        try:
            query_filters = self.query_filters(filters)
            logger.info(
                "PROXY SCREEN: %s called, predicates=%s order_by=%s %s",
                self.log_name,
                "none" if not query_filters else f"{len(query_filters.predicates)} predicates",
                order_by or "id",
                order_dir,
            )
            total = await service.count_history(filters=query_filters)
            newest_first_rows = await service.get_history(
                limit=PAGE_SIZE,
                filters=query_filters,
                order_by=order_by,
                desc=(order_dir == "desc"),
            )
            rows = list(reversed(newest_first_rows)) if self.view["reverse"] else list(newest_first_rows)
            # A row that arrived while the daemon was down exists only in the cache
            # and never reached SQLite. Replacing the cache with the DB page alone
            # made that visible row vanish on the next reload (a header click sorts
            # through SQL). Keep the cache-only rows: DB page first, then the rows
            # the DB does not know about, in the order they were cached.
            cache_only = self._cache_only_rows(rows, filters)
            if cache_only:
                rows = rows + cache_only
            # The counter never claims fewer rows than are on screen: the DB total
            # does not know about the cache-only rows, and a short DB answer must
            # not make "Showing N of M" report M < N.
            total = max(total, len(rows))
            logger.debug(
                "PROXY SCREEN: %s loaded %d/%d rows (kind=%s, cache_only=%d)",
                self.log_name,
                len(rows),
                total,
                self.kind,
                len(cache_only),
            )
            self.rows = rows
            self.total = total
            self.oldest_offset = max(total - len(rows), 0)
            self.filters = filters
            self._cache_filters = filters
            # The caches were just replaced: whatever snapshot the table had
            # describes rows that are no longer loaded. Dropping it before painting
            # means an early return below leaves "no snapshot" (rebuild from cache)
            # instead of "wrong snapshot" (prepend onto rows nobody can see).
            self.arrow = None
            arrow = rows_to_arrow(rows)
            table = await host.history_table(self.selector)
            if table is None:
                return
            if self.view["batch"]:
                # One layout pass for the whole update instead of one per widget.
                with host.history_batch():
                    table.set_data(arrow)
                    # Column widths are owned by the table itself (ProxyDataTable.fit_columns).
                    table._clear_caches()
                    table._require_update_dimensions = True
                    table.refresh()
                    if rows:
                        table.move_cursor(row=len(rows) - 1)
                    self.update_counter(host)
            else:
                self.update_counter(host)
                table.set_data(arrow)
                table._clear_caches()
                table._require_update_dimensions = True
                table.refresh()
                if rows:
                    table.move_cursor(row=0)
            # Snapshot for the older-page path: it prepends a page to this table
            # instead of rebuilding it. Anything that appends rows afterwards
            # invalidates it (`invalidate_arrow`), because a snapshot that no longer
            # matches the table would silently drop live rows on the next prepend.
            self.arrow = arrow
        except Exception:
            logger.error("%s: reload failed (kind=%s)", self.log_name, self.kind, exc_info=True)

    # ── older page ─────────────────────────────────────────────────────────────

    async def load_older(self, host: HistoryHost) -> None:
        """Load one older page when the user scrolls to the top.

        Older rows are prepended without touching what is on screen; the scroll
        offset is re-anchored by the number of prepended rows, so the user stays
        where they were instead of jumping to the top.
        """
        if self.loading_more or self.oldest_offset <= 0:
            return
        service = host.history_service()
        if service is None or not service.is_storage_ready():
            return
        self.loading_more = True
        try:
            page_offset, page_limit = page_window(self.oldest_offset, PAGE_SIZE)
            if page_limit <= 0:
                return
            older_newest_first = await service.get_history(
                offset=page_offset,
                limit=page_limit,
                filters=self.query_filters(self.filters),
            )
            if not older_newest_first:
                return
            current_rows = self.rows
            merged = merge_older(current_rows, older_newest_first)
            older_rows = merged[: len(merged) - len(current_rows)]
            self.rows = merged
            self.oldest_offset = page_offset
            await self._prepend(host, older_rows)
            self.update_counter(host)
            logger.info(
                "PROXY SCREEN: %s loaded %d older rows, oldest_offset now %d",
                self.log_name,
                len(older_rows),
                page_offset,
            )
        except Exception:
            logger.error("%s: loading older rows failed (kind=%s)", self.log_name, self.kind, exc_info=True)
        finally:
            self.loading_more = False

    async def _prepend(self, host: HistoryHost, older_rows: list[dict]) -> None:
        """Put one older page on top of the table, keeping the view anchored.

        Only the new page is converted to Arrow; the rest is the snapshot the table
        was last painted from (measured: 534 ms to rebuild 200k rows versus 1 ms for
        the page plus a concat). With no snapshot — live traffic appended rows since
        the last paint, which invalidates it — the table is rebuilt from the cache.
        """
        table = await host.history_table(self.selector, timeout=TABLE_TIMEOUT)
        if table is None:
            return
        try:
            if self.arrow is not None:
                import pyarrow as pa

                arrow = pa.concat_tables([rows_to_arrow(older_rows), self.arrow])
            else:
                arrow = rows_to_arrow(self.rows)
            self.arrow = arrow
            table.set_data(arrow)  # set_data already resets caches and dimensions
            # After prepending N rows the previously visible row sits N rows lower;
            # scrolling down by N keeps it in view instead of jumping to the top.
            table.scroll_to(y=table.scroll_y + len(older_rows), animate=False)
        except Exception:
            logger.warning("proxy: %s rows not shown after loading older page", self.log_name, exc_info=True)

    # ── live rows ──────────────────────────────────────────────────────────────

    def add_pending(self, host: HistoryHost, row: dict, delay: float) -> None:
        """Queue a live row; the first queued row starts the debounce timer."""
        self.pending.append(row)
        if self.debounce is None:
            self.debounce = host.set_timer(delay, lambda: self.flush(host))

    def flush(self, host: HistoryHost) -> None:
        """Append queued rows incrementally (`add_rows`), following the tail."""
        self.debounce = None
        if not self.pending:
            return
        new_rows = self.pending
        self.pending = []
        self.rows.extend(new_rows)
        self.total += len(new_rows)
        # The table now holds rows the Arrow snapshot knows nothing about: keeping it
        # would make the next "load older page" prepend to a stale table and drop them.
        self.invalidate_arrow()
        try:
            table = host.history_table_now(self.selector)
            if table is None:
                return
            records = [row_to_record(r) for r in new_rows]
            old_tail = len(self.rows) - len(new_rows) - 1
            was_at_tail = table.cursor_row >= old_tail
            try:
                table.add_rows(records)
            except Exception as exc:
                logger.error("PROXY SCREEN: %s: add_rows crashed: %s", self.log_name, exc, exc_info=True)
                # Fall back to full rebuild (slow but safe)
                table.set_data(rows_to_arrow(self.rows))
            if was_at_tail or table.cursor_row >= len(self.rows) - 1:
                table.scroll_end(animate=False)
        except Exception:
            logger.warning("proxy: %s pending rows not flushed", self.log_name, exc_info=True)
        finally:
            self._trim(host)

    def _trim(self, host: HistoryHost) -> None:
        """Drop the oldest rows in chunks and mark them as fetchable again.

        `add_rows()` never shifts existing row indexes, so a highlighted row keeps
        pointing at the same request while traffic streams in — until rows are dropped,
        which renumbers everything and therefore needs a repaint. That repaint is the
        expensive part (187 ms measured at the cap), so it happens once per
        `TRIM_CHUNK` rows instead of after every live batch.
        """
        if len(self.rows) <= ROWS_CACHE_MAX + TRIM_CHUNK:
            self.update_counter(host)
            return
        overflow = len(self.rows) - ROWS_CACHE_MAX
        self.rows = self.rows[overflow:]
        self.oldest_offset += overflow
        try:
            table = host.history_table_now(self.selector)
            if table is not None:
                self.arrow = rows_to_arrow(self.rows)
                table.set_data(self.arrow)  # set_data already resets caches and dimensions
                table.scroll_end(animate=False)
                logger.debug("proxy: %s trimmed %d rows, %d left", self.log_name, overflow, len(self.rows))
        except Exception:
            logger.warning("proxy: %s rows cache trim failed", self.log_name, exc_info=True)
        self.update_counter(host)

    # ── counter and snapshot ───────────────────────────────────────────────────

    def update_counter(self, host: HistoryHost) -> None:
        """Repaint "Showing N of M" for this table (no-op when the text is the same)."""
        self.counter.update(
            host.query_one,
            len(self.rows),
            self.total,
            more_available=self.oldest_offset > 0,
        )

    def invalidate_arrow(self) -> None:
        """Forget the Arrow snapshot — the table moved on without it."""
        self.arrow = None

    def clear(self) -> None:
        """Empty the table (history cleared, or a project switch dropped it)."""
        self.rows = []
        self.filters = None
        self._cache_filters = None
        self.total = 0
        self.oldest_offset = 0
        self.arrow = None
