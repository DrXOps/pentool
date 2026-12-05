"""Appending a row must not invalidate the whole table cache.

fastdatatable puts an update counter (`_update_count`) into every cell/line cache
key, so bumping it on `add_rows` makes the entire visible viewport re-render. An
append at the *end* never moves the index of a row already on screen, so the
counter is restored after the append in `ArrowBackendDataTable.add_rows`.

Measured on the Proxy/Intruder tables: +75-90 ms per live batch before, +10-21 ms
after; during an attack (17 rows/s) this was the difference between ~21 fps and
~33 fps with 4.5 ms frames instead of 24 ms.
"""

from __future__ import annotations

import pyarrow as pa

from pentool.tui.widgets.data_table import ArrowBackendDataTable


def _table() -> ArrowBackendDataTable:
    empty = pa.table(
        {
            "ID": pa.array([], type=pa.int64()),
            "Host": pa.array([], type=pa.string()),
        }
    )
    return ArrowBackendDataTable(columns=["ID", "Host"], initial_table=empty)


def test_append_keeps_the_cache_epoch() -> None:
    table = _table()
    epoch = table._update_count

    table.add_rows([(1, "a.example")])
    table.add_rows([(2, "b.example")])

    assert table.backend.row_count == 2
    assert table._update_count == epoch, "append-at-the-end must not invalidate existing caches"
    assert table.backend.get_cell_at(1, 0) == 2
    assert table.backend.get_cell_at(1, 1) == "b.example"


def test_appended_rows_are_visible_and_columns_resolve() -> None:
    """The cheap path must not skip the dimension/column bookkeeping."""
    table = _table()
    table.add_rows([(1, "a.example")])

    assert table.row_count == 1
    assert [str(c.label) for c in table.ordered_columns] == ["ID", "Host"]
    assert table.backend.get_cell_at(0, 1) == "a.example"


def test_set_data_still_invalidates_columns() -> None:
    """Replacing the data must rebuild the column cache (only appends are cheap)."""
    table = _table()
    table.add_rows([(1, "a.example")])
    assert table._ordered_columns is not None

    table.set_data(
        pa.table(
            {
                "ID": pa.array([7], type=pa.int64()),
                "Host": pa.array(["x.example"], type=pa.string()),
            }
        )
    )

    assert table.backend.row_count == 1
    assert table._ordered_columns is None, "set_data must drop the column cache"
