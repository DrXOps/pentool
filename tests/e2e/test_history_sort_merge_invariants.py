"""Regression: the cache-only merge in Proxy HTTP History keeps its invariants.

`test_history_row_survives_sort` pins the reported bug — a row that arrived while
the proxy daemon was down (cache only, never in SQLite) must survive a sort by
Host. These tests pin what that merge must *not* do: duplicate a row the DB
already returned, make the counter claim fewer rows than are on screen, push the
older-page offset negative, or keep rows that a new filter explicitly excluded.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from textual.widgets import DataTable

from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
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


async def _seed_cache(pilot, rows: list[dict]) -> tuple[object, object]:
    """Open Proxy, seed the HTTP History cache and paint the table from it."""
    from pentool.tui.screens.proxy.screen import ProxyScreen

    screen = pilot.app.query_one(ProxyScreen)
    table = screen.query_one("#request-list")
    screen._http.rows = rows
    screen._http.total = len(rows)
    screen._reload_http_history_on_switch()
    await pilot.pause()
    assert pilot.app._exception is None
    assert table.row_count == len(rows), "seeded cache rows must be visible before sorting"
    return screen, table


@pytest.mark.e2e
class TestHistorySortMergeInvariants:
    async def test_sort_does_not_duplicate_db_rows_or_break_the_counter(self) -> None:
        app = PentoolApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await _open_proxy(pilot)
            screen, table = await _seed_cache(pilot, [_row(1), _row(2), _row(3)])

            # Storage knows rows 1 and 2 (newest-first); row 3 never reached SQLite.
            screen._proxy_service.is_storage_ready = lambda: True
            screen._proxy_service.get_history = AsyncMock(return_value=[_row(2), _row(1)])
            screen._proxy_service.count_history = AsyncMock(return_value=2)

            event = MagicMock(spec=DataTable.HeaderSelected)
            event.column_index = 1  # column 1 = Host
            event.data_table = table
            screen.on_data_table_header_selected(event)
            await _settle(pilot)

            assert app._exception is None
            ids = [str(row[0]) for row in (table.get_row_at(i) for i in range(table.row_count))]
            assert sorted(ids) == ["1", "2", "3"], f"merge duplicated or dropped rows: {ids}"
            assert len(set(ids)) == len(ids), f"row duplicated by the merge: {ids}"
            # The counter must never claim fewer rows than are on screen, and the
            # older-page offset must stay fetchable-safe (never negative).
            assert screen._http.total >= table.row_count
            assert screen._http.oldest_offset >= 0

    async def test_a_new_filter_still_drops_the_cache_only_rows(self) -> None:
        """A cache-only row is kept for the same query, not for a different one."""
        app = PentoolApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await _open_proxy(pilot)
            screen, table = await _seed_cache(pilot, [_row(1), _row(2), _row(3)])

            spec = FilterSpec(predicates=[FilterPredicate("host", FilterOp.EQ, "host-1.test")])
            screen._proxy_service.is_storage_ready = lambda: True
            screen._proxy_service.get_history = AsyncMock(return_value=[_row(1)])
            screen._proxy_service.count_history = AsyncMock(return_value=1)

            # Same order the screen uses: set the filter, then reload with it.
            screen._http.filters = spec
            await screen._http.reload(screen, spec)
            await _settle(pilot)

            assert app._exception is None
            ids = [str(row[0]) for row in (table.get_row_at(i) for i in range(table.row_count))]
            assert ids == ["1"], f"rows excluded by the new filter came back: {ids}"
            assert screen._http.total == 1
            assert screen._http.oldest_offset == 0
