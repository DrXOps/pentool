"""Regression: a cache-only Proxy HTTP History row must survive a sort by Host.

Owner report: after the proxy daemon crashes, click the test row in Proxy HTTP
History and sort by Host -- the row disappears. Sorting by Host goes to SQL
(`on_data_table_header_selected` -> `_sort_table_sql` -> `tab.reload`), and
`reload()` replaces the table with whatever the storage service returns. A row
that arrived while the daemon was dead and never reached SQLite exists only in
the screen cache (`screen._http.rows`); the SQL reload silently drops it.

Expected behaviour: sorting must keep cache rows that the DB result does not
contain (merge DB rows with cache-only rows), or re-read from the cache when
the DB is missing rows -- never make a visible row vanish just because the
user clicked a column header.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from textual.widgets import DataTable

from pentool.tui.app import PentoolApp


async def _open_proxy(pilot) -> None:
    pilot.app._skip_project_guard = True
    pilot.app._switch_to("proxy")
    for _ in range(20):
        await pilot.pause()


def _row(rid: int) -> dict:
    return {
        "id": rid,
        "host": f"host-{rid}.test",
        "method": "GET",
        "url": f"http://host-{rid}.test/item/{rid}",
        "status": 200,
    }


async def _settle(pilot, frames: int = 40) -> None:
    for _ in range(frames):
        await pilot.pause(0.05)


@pytest.mark.e2e
class TestHistoryRowSurvivesSort:
    async def test_sort_by_host_keeps_cache_only_row(self) -> None:
        app = PentoolApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await _open_proxy(pilot)

            from pentool.tui.screens.proxy.screen import ProxyScreen

            screen = app.query_one(ProxyScreen)
            table = screen.query_one("#request-list")

            # Seed 3 rows into the screen cache and paint them straight from the
            # cache, no storage involved (row 3 is the "never persisted" one).
            screen._http.rows = [_row(1), _row(2), _row(3)]
            screen._http.total = 3
            screen._reload_http_history_on_switch()
            await pilot.pause()
            assert app._exception is None
            assert table.row_count == 3, "seeded cache rows must be visible before sorting"

            # Storage now returns only rows 1 and 2 (newest-first, as storage does):
            # row 3 was never written to SQLite.
            screen._proxy_service.is_storage_ready = lambda: True
            screen._proxy_service.get_history = AsyncMock(return_value=[_row(2), _row(1)])
            screen._proxy_service.count_history = AsyncMock(return_value=2)

            # Trigger the same HeaderSelected path a real header click uses.
            event = MagicMock(spec=DataTable.HeaderSelected)
            event.column_index = 1  # column 1 = Host
            event.data_table = table
            screen.on_data_table_header_selected(event)
            await _settle(pilot)

            assert app._exception is None
            # Bug on current code: reload() replaces the table with the 2 SQL rows
            # and the cache-only row 3 vanishes. The fix must merge DB rows with
            # cache-only rows (or re-read from the cache when the DB is short).
            assert table.row_count == 3, (
                "sorting by Host dropped the cache-only row: "
                f"expected 3 visible rows, got {table.row_count}; "
                "reload() overwrote the table with the 2 rows storage returned"
            )
            visible_ids = {str(row[0]) for row in (table.get_row_at(i) for i in range(table.row_count))}
            assert "3" in visible_ids, f"row 3 (never persisted) missing after sort, visible ids={visible_ids}"
