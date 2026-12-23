"""Results pipeline of the Intruder screen: intake, batching, painting, saving, detail and export.

Extracted from `IntruderScreen` (QUALITY-PLAN Q4): the screen keeps the widgets and thin
delegates; this controller owns the per-tab results lifecycle. Flush timing, batching,
filtering, save workers and log messages are unchanged from the screen implementation.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Protocol

from textual.css.query import NoMatches
from textual.widgets import Static

from pentool.api.intruder_api import IntruderResult
from pentool.collections.filter_predicate import FilterPredicate, FilterSpec
from pentool.core.logging import get_logger
from pentool.tui.screens.intruder.results_view import build_results_arrow
from pentool.tui.widgets.gauge import GaugeBar
from pentool.tui.widgets.intruder_results_table import IntruderResultsTable
from pentool.tui.widgets.request_editor import HttpView

logger = get_logger(__name__)

RESULT_COL_NAMES = ["#", "Payload(s)", "Status", "Length", "Time(ms)", "Error"]

#: How long result rows are collected before one batched append + save.
#:
#: Live attacks deliver 10-20 results/s; appending each row and saving it in its
#: own worker made the UI repaint the whole results table per result (measured
#: 24 ms/frame at 17 rows/s, ~1 s of repaint per second during an attack). One
#: flush per 200 ms paints 4-5 frames/s instead and saves the batch in one worker.
RESULT_FLUSH_INTERVAL = 0.2


def _screen_module():
    """Resolve the screen module's result helpers at call time.

    Existing unit tests monkeypatch `row_from_result` / `result_is_visible` on the
    screen module; looking them up there keeps those patches effective after the
    pipeline moved into its own module.
    """
    from pentool.tui.screens.intruder import screen as screen_module

    return screen_module


class _ResultsHost(Protocol):
    """What the results pipeline needs from the screen — and nothing more."""

    _TabId: Any

    def _get_api(self) -> Any: ...

    @property
    def app(self) -> Any: ...

    @property
    def _active_tab(self) -> Any: ...

    def _results_table(self) -> Any: ...

    def _paint_results(self, results: list[Any], table: Any, tab: Any) -> None: ...

    def _cancel_result_flush(self, tab: Any) -> None: ...

    def _clear_limit_note(self, tab: Any) -> None: ...

    def _do_load_results(self, api: Any, order_by: str | None = None, order_dir: str = "desc") -> Any: ...

    def _result_at_row(self, table: Any, row_index: int) -> Any: ...

    def _redraw_results(self) -> None: ...

    def _show_detail(self, result: Any) -> None: ...

    def _write_csv(self, path: str, rows: list[list]) -> Any: ...

    def _start_save_worker(self, coro: Any, name: str) -> Any: ...

    def _wid(self, tab_id: str, suffix: str) -> str: ...

    def _payload_prefix(self) -> str: ...

    def _sort_table_sql(
        self,
        event: Any,
        columns: list[str],
        *,
        order_by_map: dict[str, str],
        reload_cb: Callable[[str, str], Any],
    ) -> None: ...

    def refresh_header(self) -> None: ...

    def notify_user(self, message: str, **kwargs: Any) -> Any: ...

    def run_worker(self, *args: Any, **kwargs: Any) -> Any: ...

    def call_after_refresh(self, callback: Callable[..., Any], *args: Any) -> Any: ...

    def set_timer(self, delay: float, callback: Callable[[], None]) -> Any: ...

    def query_one(self, selector: str, expect_type: type | None = None, /, **kwargs: Any) -> Any: ...


class ResultsPipeline:
    """Owns the per-tab results lifecycle for one Intruder screen."""

    def __init__(self, host: _ResultsHost) -> None:
        self._host = host

    # ── Results loading ──────────────────────────────────────────────────

    def load_results_from_db(self) -> None:
        api = self._host._get_api()
        if api is None:
            return
        self._host.run_worker(
            self.do_load_results(api),
            exclusive=False,
            name=f"intruder-load-results-{time.monotonic_ns()}",
            exit_on_error=False,
        )

    async def do_load_results(self, api: Any, order_by: str | None = None, order_dir: str = "desc") -> None:
        """Load the results from SQL honouring FilterSpec and ORDER BY."""
        host = self._host
        try:
            tab = host._active_tab
            if tab is None:
                return
            sql_predicates: list[FilterPredicate] = []
            fs = tab.filter_spec
            if fs and not fs.is_empty:
                for p in fs.predicates:
                    if p.field in ("status", "length"):
                        db_field = "response_status" if p.field == "status" else "response_length"
                        sql_predicates.append(FilterPredicate(db_field, p.operator, p.value))
            sql_filter = FilterSpec(predicates=sql_predicates) if sql_predicates else None
            # Only this tab's results: without the uid every tab of the project
            # showed the same (mixed) history, which read as "results are shared
            # between tabs" and hid which attack produced a row.
            results = await api.get_results_from_db(
                limit=100000,
                tab_uid=tab.tab_uid,
                filters=sql_filter,
                order_by=order_by,
                desc=(order_dir == "desc"),
            )
        except Exception:
            logger.error("intruder: results not loaded", exc_info=True)
            return
        if not results:
            tab.all_results = []
            tab.filtered_results = []
            host._redraw_results()
            return
        if order_by:
            tab.all_results = list(results)
        else:
            tab.all_results = list(reversed(results))
        tab.filtered_results = list(tab.all_results)
        host._redraw_results()

    # ── Intake and batching ──────────────────────────────────────────────

    def handle_result(self, result: IntruderResult, tab: Any | None = None) -> None:
        """A result from a tab's attack — written into that tab, not into the active one.

        With parallel attacks the tab is captured at start and passed in here; without it
        the result would land in whatever tab is open when the response arrives.

        The row is queued rather than appended: at 10-20 results/s one append per
        result repaints the whole table far more often than the terminal can show
        (see `RESULT_FLUSH_INTERVAL`). Rows for a tab that is not on screen are
        not queued at all — its table is repainted from `filtered_results` when
        the tab is activated.
        """
        host = self._host
        if tab is None:
            tab = host._active_tab
        if tab is None:
            return
        tab.all_results.append(result)
        tab.pending_saves.append(result)
        if _screen_module().result_is_visible(
            result,
            filter_spec=tab.filter_spec,
            grep_only_match=tab.grep_only_match,
            grep_patterns=tab.grep_match_patterns,
        ):
            tab.filtered_results.append(result)
            if tab is host._active_tab:
                self.queue_result_row(result, tab)
        self.schedule_result_flush(tab)

    def queue_result_row(self, result: IntruderResult, tab: Any) -> None:
        """Build the table row now; it is painted on the next flush."""
        try:
            row = _screen_module().row_from_result(result)
            if tab.grep_extract_patterns:
                row.append(_screen_module().extract_grep_value(result, tab.grep_extract_patterns))
            tab.pending_rows.append(tuple(row))
        except Exception:
            # One row failed to render: the attack continues, but this result is
            # invisible to the user, so the traceback is worth keeping.
            logger.warning("intruder: result row not rendered", exc_info=True)

    def schedule_result_flush(self, tab: Any) -> None:
        """Arm one flush per window — a burst of results must not arm N timers."""
        if tab.flush_timer is not None:
            return
        tab.flush_timer = self._host.set_timer(RESULT_FLUSH_INTERVAL, lambda: self.flush_results(tab))

    def cancel_result_flush(self, tab: Any) -> None:
        """Drop the armed flush and everything it was holding."""
        timer, tab.flush_timer = tab.flush_timer, None
        tab.pending_rows = []
        if timer is not None:
            try:
                timer.stop()
            except Exception:  # noqa: BLE001  # logging-ok: a timer that already fired is not a failure
                logger.debug("intruder: result flush timer already gone", exc_info=True)

    def flush_results(self, tab: Any) -> None:
        """Paint queued rows in one append and save queued results in one worker."""
        host = self._host
        tab.flush_timer = None
        rows, tab.pending_rows = tab.pending_rows, []
        saves, tab.pending_saves = tab.pending_saves, []
        # The user may have switched tabs since the flush was armed: its rows
        # belong to *its* table, which is not on screen any more. They are in
        # `filtered_results` and are painted when the tab is activated.
        if rows and tab is host._active_tab:
            table = host._results_table()
            if table is not None:
                try:
                    table.add_rows(rows)
                except Exception:
                    logger.error("intruder: result rows not painted", exc_info=True)
        if saves:
            try:
                host._start_save_worker(
                    self.save_results_batch(saves, tab),
                    f"intruder-save-results-{time.monotonic_ns()}",
                )
            except Exception:
                logger.error("intruder: results not saved", exc_info=True)
        # New rows changed result_count: refresh the header counter and the
        # Clear/Export enabled state while the attack is still producing rows.
        host.refresh_header()

    async def save_results_batch(self, results: list, tab: Any) -> None:
        """Save a flush's worth of results sequentially in one worker."""
        host = self._host
        api = host._get_api()
        if api is None:
            return
        project_id = getattr(host.app, "project_id", None)
        tab_uid = getattr(tab, "tab_uid", "")
        for result in results:
            try:
                await api.save_result(result, project_id=project_id, tab_uid=tab_uid)
            except Exception:
                # One result lost, the rest of the batch still goes in.
                logger.error("intruder: result not saved", exc_info=True)

    # ── Table painting, clearing and detail ──────────────────────────────

    def add_result_row(self, result: IntruderResult, tab: Any | None = None) -> None:
        """Paint one result row immediately (single result / tests).

        The live attack path batches through `queue_result_row` instead.
        """
        host = self._host
        if tab is None:
            tab = host._active_tab
        if tab is None:
            return
        try:
            row = _screen_module().row_from_result(result)
            if tab.grep_extract_patterns:
                row.append(_screen_module().extract_grep_value(result, tab.grep_extract_patterns))
            table = host._results_table()
            if table is None:
                return
            table.add_rows([tuple(row)])
        except Exception:
            # One row failed to render: the attack continues, but this result is
            # invisible to the user, so the traceback is worth keeping.
            logger.warning("intruder: result row not rendered", exc_info=True)

    def clear_results(self) -> None:
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        try:
            table = host._results_table()
            if table is None:
                return
            table.clear_data()
        except Exception as exc:
            logger.debug("_clear_results: %s", exc, exc_info=True)
        host._cancel_result_flush(tab)
        tab.all_results = []
        tab.filtered_results = []
        tab.pending_saves = []
        host._clear_limit_note(tab)
        try:
            host.query_one(f"#{host._wid(tab.tab_id, host._TabId.PROGRESS_LABEL)}", Static).update("0/0")
            host.query_one(f"#{host._wid(tab.tab_id, host._TabId.ATTACK_PROGRESS)}", GaugeBar).reset(100)
        except NoMatches as exc:
            # The results are cleared but the progress and the "N/M" counter
            # still show the previous attack — the screen claims data it lacks.
            logger.debug("intruder: progress not reset with results: %s", exc)
        # result_count dropped to 0: disable Clear/Export and hide the header counter.
        host.refresh_header()

    def results_table(self) -> IntruderResultsTable | None:
        host = self._host
        tab = host._active_tab
        if tab is None:
            return None
        try:
            return host.query_one(f"#{host._wid(tab.tab_id, host._TabId.RESULTS_TABLE)}", IntruderResultsTable)
        except Exception as exc:
            logger.debug("intruder: results table not found: %s", exc, exc_info=True)
            return None

    def rebuild_table_data(self) -> None:
        """Repaint the table from the tab's current filter result.

        A rebuild already contains every result, so a queued flush would paint
        its rows twice — it is dropped here.
        """
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        host._cancel_result_flush(tab)
        table = host._results_table()
        if table is None:
            return
        host._paint_results(tab.all_results if not tab.filtered_results else tab.filtered_results, table, tab)

    def apply_and_display(self, results: list[IntruderResult], table: Any) -> None:
        """Filter the results, remember the survivors and paint them."""
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        tab.filtered_results = [
            result
            for result in results
            if _screen_module().result_is_visible(
                result,
                filter_spec=tab.filter_spec,
                grep_only_match=tab.grep_only_match,
                grep_patterns=tab.grep_match_patterns,
            )
        ]
        host._paint_results(tab.filtered_results, table, tab)

    def paint_results(self, results: list[IntruderResult], table: Any, tab: Any) -> None:
        """One place that turns results into an Arrow table and shows it."""
        try:
            arrow = build_results_arrow(
                results,
                column_names=RESULT_COL_NAMES,
                extract_patterns=tab.grep_extract_patterns,
            )
            if arrow is None:
                table.clear_data()
                return
            table.set_data(arrow)
        except Exception:
            # The table shows stale or partial rows — the user reads them as current.
            logger.warning("intruder: results table not repainted", exc_info=True)

    @staticmethod
    def extract_grep_value(result: IntruderResult, patterns: list[str] | None = None) -> str:
        """First capture group (or full match) of the first pattern that hits."""
        return _screen_module().extract_grep_value(result, patterns)

    def redraw_results(self) -> None:
        self.rebuild_table_data()

    def result_at_row(self, table: Any, row_index: int) -> IntruderResult | None:
        host = self._host
        tab = host._active_tab
        if tab is None:
            return None
        try:
            from textual.coordinate import Coordinate

            coord = Coordinate(row_index, 0)
            cell = table.get_cell_at(coord)
            row_number = int(str(cell))
        except (ValueError, TypeError, IndexError):
            row_number = -1
        if row_number >= 0:
            for r in tab.filtered_results:
                if r.request_number == row_number:
                    return r
        if 0 <= row_index < len(tab.filtered_results):
            return tab.filtered_results[row_index]
        return None

    def handle_header_selected(self, event: Any) -> None:
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        table_id = host._wid(tab.tab_id, host._TabId.RESULTS_TABLE)
        if event.data_table.id != table_id:
            return
        host._sort_table_sql(
            event,
            RESULT_COL_NAMES,
            order_by_map={
                "#": "request_number",
                "Payload(s)": "payload_values",
                "Status": "response_status",
                "Length": "response_length",
                "Time(ms)": "response_time_ms",
                "Error": "error",
            },
            reload_cb=lambda order_by, order_dir: (
                host._do_load_results(host._get_api(), order_by=order_by, order_dir=order_dir)
                if host._get_api()
                else None
            ),
        )

    def handle_row_selected(self, event: Any) -> None:
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        table_id = host._wid(tab.tab_id, host._TabId.RESULTS_TABLE)
        if event.data_table.id != table_id:
            return
        result = host._result_at_row(event.data_table, event.cursor_row)
        if result is None:
            return
        host._show_detail(result)

    def handle_row_highlighted(self, event: Any) -> None:
        if not event.data_table.id:
            return
        # Check whether this belongs to our results-table (per-tab)
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        table_id = host._wid(tab.tab_id, host._TabId.RESULTS_TABLE)
        if event.data_table.id != table_id:
            return
        result = host._result_at_row(event.data_table, event.cursor_row)
        if result is None:
            return
        host._show_detail(result)

    def show_detail(self, result: IntruderResult) -> None:
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        tab.current_result = result
        req_raw = result.request_raw or ""
        resp_raw = result.response_raw or ""
        try:
            panel = host.query_one(f"#{host._wid(tab.tab_id, host._TabId.INTRUDER_DETAIL_PANEL)}")
            panel.display = True
        except Exception as exc:
            logger.warning("INTRUDER: _show_detail panel query failed: %s", exc, exc_info=True)
        host.call_after_refresh(self.load_detail_content, req_raw, resp_raw)

    def load_detail_content(self, req_raw: str, resp_raw: str) -> None:
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        try:
            req_view = host.query_one(f"#{host._wid(tab.tab_id, host._TabId.DETAIL_REQUEST)}", HttpView)
            req_view.load_raw_http(req_raw)
        except Exception:
            logger.warning("intruder: detail request view not filled", exc_info=True)
        try:
            resp_view = host.query_one(f"#{host._wid(tab.tab_id, host._TabId.DETAIL_RESPONSE)}", HttpView)
            if resp_raw:
                # The payload marker is highlighted and the view jumps to the first
                # occurrence: finding a reflection in a long body by eye is what
                # makes Intruder slow to read (BUG-36).
                prefix = host._payload_prefix()
                resp_view.load_raw_http(resp_raw, highlight_terms=[prefix] if prefix else None)
                if prefix:
                    resp_view.scroll_to_match(prefix)
            else:
                resp_view.clear()
        except Exception:
            logger.warning("intruder: detail response view not filled", exc_info=True)

    def hide_detail(self) -> None:
        host = self._host
        tab = host._active_tab
        if tab is None:
            return
        try:
            panel = host.query_one(f"#{host._wid(tab.tab_id, host._TabId.INTRUDER_DETAIL_PANEL)}")
            panel.display = False
            tab.current_result = None
        except NoMatches as exc:
            # The detail panel is not in the tree (the tab is not mounted).
            # `current_result` is reset in the same `try`, so the selected result
            # stays alongside the panel — hence a log line, not silence.
            logger.debug("intruder: detail panel not hidden: %s", exc)

    # ── CSV export ───────────────────────────────────────────────────────

    def export_csv(self) -> None:
        host = self._host
        tab = host._active_tab
        if not tab or not tab.all_results:
            host.notify_user("No results to export", severity="warning", timeout=3)
            return
        from pentool.tui.dialogs.file_selector import FileSelectorDialog, FileSelectorMode

        def _on_path(path: str | None) -> None:
            if not path:
                return
            if not path.endswith(".csv"):
                path += ".csv"
            tab = host._active_tab
            rows = (
                [
                    [
                        r.request_number,
                        " | ".join(r.payload_values),
                        r.response_status or "",
                        r.response_length or "",
                        r.response_time_ms or "",
                        r.error or "",
                        r.timestamp.isoformat(),
                    ]
                    for r in tab.all_results
                ]
                if tab
                else []
            )
            host.run_worker(host._write_csv(path, rows), exclusive=False, name="intruder-export-csv")

        host.app.push_screen(
            FileSelectorDialog(mode=FileSelectorMode.SAVE, title="Save CSV"),
            _on_path,
        )

    async def write_csv(self, path: str, rows: list[list]) -> None:
        """Write the CSV off the UI thread (a large attack can hold many rows)."""
        import asyncio
        import csv

        def _write() -> None:
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["#", "Payloads", "Status", "Length", "Time(ms)", "Error", "Timestamp"])
                writer.writerows(rows)

        try:
            await asyncio.to_thread(_write)
        except OSError as exc:
            from pentool.core.error_guard import err

            err(exc, "Intruder export failed", self._host, severity="error")
            return
        self._host.notify_user(f"Exported to {path}", timeout=4)
