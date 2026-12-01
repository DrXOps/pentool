"""Mixins for screens with a DataTable: sorting.

All project tables inherit from ArrowBackendDataTable and have safe_sort.
The mixin only manages the sorting state and the arrows.

Supports two modes:
- buffer_sort (default) — via in-memory DataTable.sort() (safe_sort)
- sql_sort — via ORDER BY in a storage SQL query (order_by_map is passed in)

Usage::

    class MyScreen(Screen, SortableTableMixin):
        _COL_NAMES = ["ID", "Host", "Method"]

        def on_data_table_header_selected(self, event):
            self._sort_table(event, self._COL_NAMES)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from textual_fastdatatable import DataTable

logger = logging.getLogger(__name__)


@dataclass
class SortState:
    """Which column is sorted and in which direction.

    A *state object*, not screen fields: a screen with two sortable tables (Proxy:
    HTTP History + WS History) used to keep one `_sort_col` for both, so clicking a
    header in one table re-used the other table's column index as "the same column"
    and flipped its direction. Every table now carries its own.
    """

    col: int | None = None
    reverse: bool = False


class SortableTableMixin:
    """Mixin for a screen with a sortable table.

    All tables have safe_sort (ArrowBackendDataTable). The mixin manages
    the sort state (screen-wide by default, or a `SortState` passed per table)
    and the ▲▼ arrows.

    For SQL sorting (ORDER BY) set order_by_map — a dict
    {column_name: db_field_name}. It is passed via _sort_table_sql().
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._sort  # noqa: B018 - creates the state; see the property below

    @property
    def _sort(self) -> SortState:
        """Sort state of this screen, created on first use.

        Created lazily (and not in `__init__` alone) because the mixin is also used
        by objects that never run its `__init__` — test doubles, and screens whose
        base class sets the state as a class attribute. A property that raises
        `AttributeError` on the first click would be worse than the bug it fixes.
        """
        state = self.__dict__.get("_sort_state")
        if state is None:
            state = SortState()
            self.__dict__["_sort_state"] = state
        return state

    @property
    def _sort_col(self) -> int | None:
        return self._sort.col

    @_sort_col.setter
    def _sort_col(self, value: int | None) -> None:
        self._sort.col = value

    @property
    def _sort_reverse(self) -> bool:
        return self._sort.reverse

    @_sort_reverse.setter
    def _sort_reverse(self, value: bool) -> None:
        self._sort.reverse = value

    def _sort_table(
        self,
        event: DataTable.HeaderSelected,
        col_names: list[str],
        state: SortState | None = None,
    ) -> None:
        """Sorting via safe_sort (in-memory buffer).

        Args:
            event: HeaderSelected from DataTable
            col_names: column names for the arrows
            state: sort state of this table; None — the screen's own
        """
        sort = state if state is not None else self._sort
        idx = event.column_index
        sort.reverse = (sort.col == idx) and not sort.reverse
        sort.col = idx

        table = event.data_table
        col_name = col_names[idx] if idx < len(col_names) else ""
        if not col_name:
            return

        if hasattr(table, "safe_sort"):
            table.safe_sort(col_name, "descending" if sort.reverse else "ascending")

        self._update_sort_arrows(table, col_names, state=sort)

    def _sort_table_sql(
        self,
        event: DataTable.HeaderSelected,
        col_names: list[str],
        order_by_map: dict[str, str],
        reload_cb: callable,  # noqa: ANN201
        state: SortState | None = None,
    ) -> None:
        """SQL sorting: reloads the table via ORDER BY from the DB.

        Args:
            event: HeaderSelected from DataTable
            col_names: column names for the arrows
            order_by_map: {column_name: SQL field name}
            reload_cb: async callable(order_by, order_dir) → reload
            state: sort state of this table; None — the screen's own
        """
        sort = state if state is not None else self._sort
        idx = event.column_index
        col_name = col_names[idx] if idx < len(col_names) else ""
        if not col_name or col_name not in order_by_map:
            self._sort_table(event, col_names, state=sort)
            return

        sort.reverse = (sort.col == idx) and not sort.reverse
        sort.col = idx

        order_col = order_by_map[col_name]
        order_dir = "desc" if sort.reverse else "asc"

        # Reload from the DB with SQL sorting
        self.run_worker(reload_cb(order_by=order_col, order_dir=order_dir))

        # The reload swaps rows, not columns, so the arrows can be set right away.
        # Passing the real table matters: `None` used to reach _update_sort_arrows and
        # the resulting AttributeError was swallowed by a broad except — the arrow never
        # appeared on the SQL-sorted tables (proxy history, intruder results).
        self._update_sort_arrows(event.data_table, col_names, state=sort)

    def _update_sort_arrows(
        self,
        table: DataTable | None,
        col_names: list[str],
        state: SortState | None = None,
    ) -> None:
        """Show the ▲/▼ arrow on the active sort column."""
        sort = state if state is not None else self._sort
        if table is None:
            logger.debug("_update_sort_arrows: no table to update")
            return
        try:
            for i, name in enumerate(col_names):
                col = table.ordered_columns[i]
                base = name.rstrip(" ▲▼")
                if i == sort.col:
                    arrow = "▼" if sort.reverse else "▲"
                    col.label = f"{base} {arrow}"
                else:
                    col.label = base
            table.refresh()
        except (AttributeError, IndexError) as exc:
            # A table without ordered_columns (a stub in a test) must not break sorting.
            logger.debug("_update_sort_arrows: %s", exc)
