"""HTTP-history pipeline of the Proxy screen.

Extracted from `ProxyScreen` (ARCH-PROXY-1): rows, paging, reload, live-row
append/update, filtering, selection details and project reload live here. The
screen keeps thin delegates so Textual event handlers stay on the widget class
and existing call sites/tests keep working. Behaviour, log messages and worker
groups are unchanged.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from textual.css.query import NoMatches

from pentool.api.proxy_api import InterceptedRequest
from pentool.collections.filter_predicate import FilterSpec
from pentool.core.logging import get_logger
from pentool.tui.screens.proxy.history_view import pick_row
from pentool.tui.widgets.inspector_panel import InspectorPanel
from pentool.tui.widgets.proxy_data_table import ProxyDataTable as DataTable
from pentool.tui.widgets.proxy_helpers import COL_NAMES as _COL_NAMES
from pentool.tui.widgets.request_editor import HttpView

logger = get_logger(__name__)

# Minimum interval between full filtered reloads of the HTTP History table.
# While a filter is active, every live request used to trigger a full reload
# (COUNT + SELECT + Arrow rebuild + refresh) in the main loop — under dense
# background traffic this starved the Textual renderer ("UI froze for tens of
# seconds"). Coalescing to one reload per window keeps the list fresh without
# drowning the renderer.
_FILTER_RELOAD_DEBOUNCE_S = 0.6

#: Everything that differs between the two history tables. They were two copies of one
#: pipeline and drifted (HTTP reversed the page for a log-tail view, WS did not; only WS
#: added the `is_websocket` predicate; HTTP repainted its counter inside one batch). The
#: differences are data here, the pipeline is one method.
#:
#: The newer-page pipeline is `_reload_history(kind)`; the older-page pipeline is
#: `_load_more_history(kind)`. Both read the same table, so a difference between the two
#: tables can only be expressed here — that is the point of the dict.
#: What differs between the two history tables — everything else (rows, paging,
#: counter, sort state, Arrow snapshot, the debounce buffer) lives in
#: `history_tab.HistoryTab`, one object per table. A third history table means one
#: entry here plus one `HistoryTab` instance.
HISTORY_VIEWS: dict[str, dict[str, object]] = {
    "http": {
        "log_name": "http-history",
        "table_id": "#request-list",
        "count_id": "#history-count",
        # HTTP History is a log tail: storage order reversed, cursor on the newest
        # row, and the whole update painted inside one batch.
        "reverse": True,
        "cursor": "last",
        "batch": True,
        "only_websocket": False,
    },
    "ws": {
        "log_name": "ws-history",
        "table_id": "#ws-request-list",
        "count_id": "#ws-history-count",
        "reverse": False,
        "cursor": "first",
        "batch": False,
        "only_websocket": True,
    },
}

#: Detail panes per history kind: (request editor, response viewer, inspector or None).
DETAIL_PANES: dict[str, tuple[str, str, str | None]] = {
    "http": ("#req-editor", "#resp-viewer", "#inspector-panel"),
    "ws": ("#ws-req-editor", "#ws-resp-viewer", None),
}


# ── Table lookup and HistoryTab host ─────────────────────────────────────────


async def table_or_wait(host: Any, selector: str, timeout: float = 2.0) -> Any | None:
    """Return the table, waiting for it to mount (lazy sub-tabs mount a frame later).

    Reloading history used to query the table directly: on a rebuilt sub-tab the widget was
    not there yet, the query raised `NoMatches`, the rows were cached but never painted and
    the user saw an empty history until a manual filter. Waiting is the honest fix — the
    data is already fetched by then.
    """
    waited = 0.0
    while waited <= timeout:
        try:
            return host.query_one(selector, DataTable)
        except NoMatches:
            await asyncio.sleep(0.02)
            waited += 0.02
    logger.warning("proxy: table %s did not mount in %.1fs — history not painted", selector, timeout)
    return None


def history_tab(host: Any, kind: str) -> Any:
    """The state object of one history table (see `history_tab.py`)."""
    return host._http if kind == "http" else host._ws


def history_service(host: Any) -> Any:
    """The proxy storage service, or None while it is not open yet."""
    return host._proxy_service


async def history_table(host: Any, selector: str, timeout: float = 2.0) -> Any:
    """The mounted table, waiting up to *timeout*; None when it never appears."""
    return await host._table_or_wait(selector, timeout=timeout)


def history_table_now(host: Any, selector: str) -> Any:
    """The mounted table right now, or None — never waits, never raises."""
    try:
        return host.query_one(selector, DataTable)
    except NoMatches as exc:
        logger.debug("proxy: history table %s is not mounted: %s", selector, exc)
        return None


def history_batch(host: Any) -> Any:
    """Context manager for one layout pass over several widget updates."""
    return host.app.batch_update()


# ── pipelines: thin delegations, the work is in HistoryTab ───────────────────


async def reload_history(
    host: Any,
    kind: str,
    filters: FilterSpec | None = None,
    order_by: str | None = None,
    order_dir: str = "desc",
) -> None:
    """Load/reload the newest page of one history table from storage."""
    await host._history_tab(kind).reload(host, filters, order_by, order_dir)


async def reload_table(
    host: Any,
    filters: FilterSpec | None = None,
    order_by: str | None = None,
    order_dir: str = "desc",
) -> None:
    """HTTP History: the shared pipeline with the HTTP view configuration."""
    await host._reload_history("http", filters, order_by, order_dir)


async def reload_ws_table(
    host: Any,
    filters: FilterSpec | None = None,
    order_by: str | None = None,
    order_dir: str = "desc",
) -> None:
    """WS History: the shared pipeline with the WS view configuration."""
    await host._reload_history("ws", filters, order_by, order_dir)


async def load_more_history(host: Any, kind: str = "http") -> None:
    """Load one older page of one history table (see `HistoryTab.load_older`)."""
    await host._history_tab(kind).load_older(host)


async def load_more_ws_history(host: Any) -> None:
    """WS History: the shared older-page pipeline with the WS view configuration."""
    await host._load_more_history("ws")


def update_history_count_label(host: Any) -> None:
    """HTTP History counter ("Showing N of M")."""
    host._http.update_counter(host)


def update_ws_history_count_label(host: Any) -> None:
    """WS History counter — the same rule and the same text cache as HTTP."""
    host._ws.update_counter(host)


def invalidate_history_arrow(host: Any, kind: str) -> None:
    """Forget the Arrow snapshot of *kind* — the table moved on without it."""
    host._history_tab(kind).invalidate_arrow()


def on_proxy_data_table_scrolled_to_top(host: Any, event: Any) -> None:
    """Load one older page when a history table hits the top (infinite scroll).

    The table id → history kind mapping is read from `_HISTORY_VIEWS`, so a third
    history table only has to be added there. A table the views do not know is not
    a history table: nothing to page in, hence the quiet return.
    """
    kind = next(
        (name for name, view in host._HISTORY_VIEWS.items() if view["table_id"] == f"#{event.table_id}"),
        None,
    )
    if kind is None:
        logger.debug("proxy: scrolled-to-top from %s — not a history table", event.table_id)
        return
    host.run_worker(host._load_more_history(kind), group="proxy-history")


# ── project load / reload / clear ────────────────────────────────────────────


def load_from_project(host: Any) -> None:
    """Called after a project switch — reloads the table from the (already switched) storage."""
    host.run_worker(host._reload_from_storage())


async def reload_from_proxy(host: Any) -> None:
    """Sync storage from the in-memory proxy (for history clear/reset)."""
    if host._proxy_service is None:
        return
    for _ in range(50):
        if host._proxy_service.is_storage_ready():
            break
        await asyncio.sleep(0.1)
    if not host._proxy_service.is_storage_ready():
        logger.error("_reload_from_proxy: storage not ready")
        return
    await host._proxy_service.reload_from_proxy(host._get_proxy_api())
    await host._reload_table()


async def reload_project(host: Any, db_path: str) -> None:
    """Read the project that is now open (contract: ProjectReloadable)."""
    await host._reload_from_storage(is_new=False)


async def clear_view(host: Any) -> None:
    """Empty the table and the detail panels — the project behind them changed."""
    try:
        await host._do_clear_table()
    except Exception as exc:
        # The table still shows the previous project's rows.
        logger.debug("proxy: table not cleared for a new project: %s", exc, exc_info=True)
    try:
        host.query_one("#req-editor").clear()
        host.query_one("#resp-viewer").clear()
    except NoMatches as exc:
        # Panels keep the previous project's request — it reads as loaded.
        logger.debug("proxy: detail panels not cleared: %s", exc)
    host._selected_req_id = None


async def reset_for_new_project(host: Any) -> None:
    """A brand-new project starts with an empty scope, not the old one."""
    await host._reload_from_storage(is_new=True)


async def reload_from_storage(host: Any, is_new: bool = False) -> None:
    """Reload the table from current storage without clearing data."""
    if host._proxy_service is None:
        return
    for _ in range(60):
        if host._proxy_service.is_storage_ready():
            break
        await asyncio.sleep(0.1)
    if not host._proxy_service.is_storage_ready():
        logger.error("_reload_from_storage: storage not ready after 6s")
        return
    logger.info("PROXY SCREEN: _reload_from_storage: storage ready, loading tables")
    await host._reload_table()
    await host._reload_ws_table()
    # Reload the per-project Scope host list AND "Skip out-of-scope" flag
    # for the DB we just switched to — neither must leak from whatever
    # project was open before (see _load_scope_setting docstring for the
    # "★ Scope button stops working after reopening an older project"
    # bug this fixes). is_new propagates so a brand-new project starts
    # with an empty scope rather than inheriting the previous project's.
    await host._load_scope_setting(is_new=is_new)
    await host._load_enforce_scope_setting()
    logger.info("PROXY SCREEN: _reload_from_storage: tables reloaded")


# ── live row add/update ──────────────────────────────────────────────────────


def cleanup_pending_req_ids(host: Any) -> None:
    """Periodic cleanup of stale _pending_req_ids (requests never completed)."""
    cutoff = time.time() - 600  # 10 minutes
    stale_ids = [req_id for req_id, ts in host._pending_req_ids_ts.items() if ts < cutoff]
    for req_id in stale_ids:
        host._pending_req_ids.pop(req_id, None)
        host._pending_req_ids_ts.pop(req_id, None)
    if stale_ids:
        logger.debug("PROXY SCREEN: _cleanup_pending_req_ids: removed %d stale entries", len(stale_ids))


async def wait_for_row_id(host: Any, req: InterceptedRequest) -> int | None:
    """Wait until _store_request replaces the -1 sentinel with a real row_id."""
    for _ in range(50):
        row_id = host._pending_req_ids.get(req.id)
        if row_id is not None and row_id != -1:
            return row_id
        if req.id not in host._pending_req_ids:
            return None
        await asyncio.sleep(0.1)
    return host._pending_req_ids.get(req.id)


async def update_and_reload(host: Any, req: InterceptedRequest) -> None:
    _t0 = time.monotonic()
    if host._proxy_service is None or not host._proxy_service.is_storage_ready():
        return
    await host._wait_for_row_id(req)
    _t1 = time.monotonic()
    actual_row_id = host._pending_req_ids.pop(req.id, None)
    host._pending_req_ids_ts.pop(req.id, None)
    if actual_row_id and actual_row_id != -1:
        if getattr(req, "was_modified", False):
            await host._proxy_service.update_request(actual_row_id, req)
        if req.get_response() is not None:
            await host._proxy_service.update_response(actual_row_id, req.get_response())
    elif req.get_response() is not None:
        # Either never stored (actual_row_id is None) or _wait_for_row_id
        # timed out while _store_request was still in flight, leaving the
        # -1 sentinel behind (actual_row_id == -1). In both cases the
        # response would otherwise be silently dropped from HTTP History —
        # store the full request+response now instead of losing it.
        new_row_id = await host._proxy_service.store_request(req)
        if new_row_id is not None:
            actual_row_id = new_row_id
    if req.is_websocket:
        if actual_row_id and actual_row_id != -1:
            if host._http.filters:
                # With filters active (including "Comments: ON") reload the
                # whole WS table from the DB, so the 💬 marker and the
                # filtering take effect immediately (same as HTTP).
                host._schedule_filter_reload()
            else:
                host._append_ws_row_to_table(req, actual_row_id)
        else:
            # Never stored / id unknown — fall back to a full WS reload.
            await host._reload_ws_table()
    _t2 = time.monotonic()
    if (_t2 - _t0) > 0.2:
        logger.warning(
            "PROXY SCREEN: _update_and_reload slow: wait_row_id=%.1fms update_resp=%.1fms total=%.1fms req=%s %s",
            (_t1 - _t0) * 1000,
            (_t2 - _t1) * 1000,
            (_t2 - _t0) * 1000,
            req.method,
            req.url[:60],
        )
    elif host._http.filters:
        host._schedule_filter_reload()
    elif actual_row_id and actual_row_id != -1:
        host._append_row_to_table(req, actual_row_id)
    else:
        await host._reload_table(None)


def schedule_filter_reload(host: Any) -> None:
    """Coalesce full filtered reloads while live traffic is streaming in.

    See _FILTER_RELOAD_DEBOUNCE_S. The first pending request reloads
    immediately-ish; any further requests within the window only mark it
    pending, and one final reload fires after the window closes. This stops
    the per-request full-table rebuild that froze the UI."""
    host._filter_reload_pending = True
    if host._filter_reload_timer is not None:
        return  # already scheduled — later reload coalesces into it
    host._filter_reload_timer = host.set_timer(
        _FILTER_RELOAD_DEBOUNCE_S,
        lambda: host.run_worker(host._flush_filter_reload()),
    )


async def flush_filter_reload(host: Any) -> None:
    """Fire one coalesced filtered reload (debounce window has closed)."""
    host._filter_reload_timer = None
    if not host._filter_reload_pending:
        return
    host._filter_reload_pending = False
    await host._reload_table(host._http.filters)
    await host._reload_ws_table(host._http.filters)


def append_row_to_table(host: Any, req: InterceptedRequest, row_id: int) -> None:
    """Incrementally add a single row — debounced at 150 ms.

    Multiple rapid row arrivals (e.g. burst traffic) are batched into
    one ArrowBackend rebuild, avoiding per-request redraws.
    """
    parsed = req.to_parsed_request()
    url = parsed.url or ""
    ts = time.time()
    row: dict = {
        "id": row_id,
        "host": parsed.headers.get("Host", "").split(":")[0] or url.split("/")[2] if "://" in url else url,
        "method": req.method or "",
        "url": url,
        "status_code": req.get_response().status if req.get_response() else None,
        "length": len((req.get_response().body or "").encode("utf-8")) if req.get_response() else None,
        "timestamp": ts,
        "is_websocket": req.is_websocket,
    }
    # Adaptive debounce: if a burst just drained, start fast; if the burst count
    # keeps growing, use the slow delay so the main loop does not drown in table
    # rebuilds. The queue and its timer handle belong to the tab.
    now = time.time()
    if now - host._last_append_burst_ts < 0.5:
        host._append_burst_count += 1
    else:
        host._append_burst_count = 0
    host._last_append_burst_ts = now
    delay = host._append_debounce_slow if host._append_burst_count > 10 else host._append_debounce_fast
    host._http.add_pending(host, row, delay)


def flush_pending_rows(host: Any) -> None:
    """Append queued HTTP rows incrementally (see `HistoryTab.flush`)."""
    host._http.flush(host)


def append_ws_row_to_table(host: Any, req: InterceptedRequest, row_id: int) -> None:
    """Incrementally add a single WS row — debounced like HTTP.

    Same tail-append as _append_row_to_table, but for the WS History table.
    Using incremental add_rows() (instead of _reload_ws_table) keeps any
    scroll-up pagination the user was navigating intact: a new live WS row
    only touches the tail, it never resets the loaded-older-rows offset.
    """
    parsed = req.to_parsed_request()
    url = parsed.url or ""
    ts = time.time()
    row: dict = {
        "id": row_id,
        "host": parsed.headers.get("Host", "").split(":")[0] or url.split("/")[2] if "://" in url else url,
        "method": req.method or "",
        "url": url,
        "status_code": req.get_response().status if req.get_response() else None,
        "length": len((req.response.body or "").encode("utf-8")) if req.response else None,
        "timestamp": ts,
        "is_websocket": True,
    }
    host._ws.add_pending(host, row, 0.15)


def flush_pending_ws_rows(host: Any) -> None:
    """Append queued WS rows incrementally (see `HistoryTab.flush`).

    A live WS row only touches the tail, so any scroll-up pagination the user
    was navigating stays intact.
    """
    host._ws.flush(host)


# ── selection and details ────────────────────────────────────────────────────


def select_row(host: Any, row_idx: int) -> None:
    """Highlight of an HTTP History row → details, debounced by 0.25 s.

    The debounce exists because the highlight event fires while the cursor moves
    through rows; loading details for every passed row would flood the storage.
    """
    row = pick_row(host._http.rows, row_idx)
    if row is None:
        return
    new_id = row.get("id")
    if new_id is None or new_id == host._selected_req_id:
        return
    host._selected_req_id = new_id
    if host._highlight_debounce_handle is not None:
        host._highlight_debounce_handle.stop()
    host._highlight_debounce_handle = host.set_timer(0.25, lambda: host._debounced_load(new_id))


def select_ws_row(host: Any, row_idx: int) -> None:
    """Highlight of a WS History row → details, loaded at once (WS rows are few)."""
    row = pick_row(host._ws.rows, row_idx)
    if row is None:
        return
    row_id = row.get("id")
    if row_id is None or row_id == host._selected_ws_req_id:
        return
    host._selected_ws_req_id = row_id
    host.run_worker(host._load_ws_row_details(row_id))


def on_data_table_row_selected(host: Any, event: Any) -> None:
    if event.data_table.id == "ws-request-list":
        host._select_ws_row(event.cursor_row)
    else:
        host._select_row(event.cursor_row)


def on_comment_icon_clicked(host: Any, event: Any) -> None:
    """Single left-click landing in the Host column opens the comment
    dialog directly when that row has a comment (💬 marker) — this is
    the explicit "click the icon" behavior requested, distinct from
    Enter/double-click which just select the row as usual."""
    if event.row_index < 0 or event.column_index != 1:  # column 1 = Host
        return
    if not (0 <= event.row_index < len(host._http.rows)):
        return
    row = host._http.rows[event.row_index]
    comment = str(row.get("comment", "") or "")
    if comment.strip():
        host._comment_dialog(initial_comment=comment)


def on_data_table_row_highlighted(host: Any, event: Any) -> None:
    """Row highlighted → load details with debounce."""
    try:
        if event.data_table.id == "ws-request-list":
            host._select_ws_row(event.cursor_row)
        else:
            host._select_row(event.cursor_row)
    except Exception:
        logger.exception("PROXY SCREEN: on_data_table_row_highlighted crashed")


def on_data_table_cell_highlighted(host: Any, event: Any) -> None:
    """Give focus to DataTable on any cursor movement — required for mouse scroll."""
    try:
        event.data_table.focus()
    except Exception:
        # Without focus the mouse wheel stops paging the table — which users
        # read as "scrolling broke". Otherwise it looks like a Textual bug.
        # A traceback, because focus in Textual can fail for various reasons
        # and a single line cannot tell them apart.
        logger.exception("proxy: table not focused on cell highlight")


def debounced_load(host: Any, row_id: int | None) -> None:
    """Run _load_row_details with guard against widget-removed race."""
    try:
        app = host.app
        if not app.is_running:
            return
    except Exception:
        # The widget is already unmounted: `self.app` walks up the parent chain
        # and finds no app (Textual raises `NoActiveAppError`, which lives in a
        # private module — importing it for a single handler costs more than
        # logging a traceback).
        logger.exception("proxy: debounced load skipped, app not usable")
        return
    host.run_worker(host._load_row_details(row_id))


async def load_row_details(host: Any, row_id: int | None) -> None:
    if row_id is None or host._proxy_service is None or not host._proxy_service.is_storage_ready():
        return
    entry = await host._proxy_service.get_full_entry(row_id)
    if entry is None:
        return
    # Selection race guard: by the time get_full_entry() returns, the
    # user may have clicked a different row — drawing the stale entry
    # would make the request/response panels show a request that no
    # longer matches the highlighted row. Drop it if the target id moved.
    if host._selected_req_id is not None and row_id != host._selected_req_id:
        return
    host.call_after_refresh(host._render_entry_details, entry, "http")


async def load_ws_row_details(host: Any, row_id: int) -> None:
    if host._proxy_service is None or not host._proxy_service.is_storage_ready():
        return
    entry = await host._proxy_service.get_full_entry(row_id)
    if entry is None:
        return
    # Same selection race guard as _load_row_details — ignore stale loads,
    # but keyed on the WS table's own selection (see _selected_ws_req_id).
    if host._selected_ws_req_id is not None and row_id != host._selected_ws_req_id:
        return
    host.call_after_refresh(host._render_entry_details, entry, "ws")


def on_data_table_header_selected(host: Any, event: Any) -> None:
    """Sort one history table by clicking its header.

    Each table carries its own `SortState` (in its `HistoryTab`): with one shared
    state, clicking a header in WS History then in HTTP History treated the other
    table's column index as "the same column" and flipped the wrong direction, so
    the SQL `ORDER BY` did not match the arrow the user saw.
    """
    order_by_map = {
        "ID": "id",
        "Host": "host",
        "Method": "method",
        "URL": "url",
        "Status": "status_code",
        "Size": "length",
        "Time": "timestamp",
    }
    tab = host._ws if event.data_table.id == "ws-request-list" else host._http
    host._sort_table_sql(
        event,
        _COL_NAMES,
        order_by_map=order_by_map,
        reload_cb=lambda order_by, order_dir: tab.reload(host, tab.filters, order_by, order_dir),
        state=tab.sort,
    )


def on_http_filter_changed(host: Any, event: Any) -> None:
    """HTTP History filter changed → reload."""
    spec = event.spec if event.spec and not event.spec.is_empty else None
    host._http.filters = spec
    host.run_worker(host._reload_table(spec))


def on_ws_filter_changed(host: Any, event: Any) -> None:
    """WS History filter changed → reload."""
    spec = event.spec if event.spec and not event.spec.is_empty else None
    host._ws.filters = spec
    host.run_worker(host._reload_ws_table(spec))


def selected_entry_id(host: Any, kind: str) -> int | None:
    """The highlighted row id of that tab — the race guard is keyed per table."""
    return host._selected_req_id if kind == "http" else host._selected_ws_req_id


def render_entry_details(host: Any, entry: dict, kind: str = "http") -> None:
    """Paint one history entry into the detail panes of its own tab.

    HTTP History and WS History kept a copy of this each, and the copies drifted: the WS
    one had no inspector, the comment was stashed at a different moment, and the log
    messages described different symptoms. The panes differ only by ids, so the ids are
    data (`_DETAIL_PANES`) and the painting is one function.
    """
    entry_id = entry.get("id")
    selected = host._selected_entry_id(kind)
    if selected is not None and entry_id is not None and entry_id != selected:
        return
    host._rendered_entry = entry
    req_editor_id, resp_viewer_id, inspector_id = DETAIL_PANES[kind]

    from pentool.utils.parser import ParsedRequest, ParsedResponse

    req_headers = entry.get("request_headers") or {}
    parsed_req = ParsedRequest(
        method=entry.get("method", "GET"),
        url=entry.get("url", ""),
        headers=req_headers if isinstance(req_headers, dict) else {},
        body=entry.get("request_body", "") or "",
    )
    try:
        from pentool.utils.parser import build_http_request

        raw_req = build_http_request(parsed_req)
        host.query_one(req_editor_id, HttpView).load_raw_http(raw_req)
    except Exception:
        # The editor keeps the previous request — so under the selected row a foreign
        # one is shown. The worst of the silent outcomes here.
        logger.warning("proxy: %s request panel not filled for entry %s", kind, entry_id, exc_info=True)

    # The comment is not a persistent field: stash it so the "View/Edit Comment" dialog
    # has the current value without re-querying.
    host._current_comment = entry.get("comment", "") or ""

    resp_headers = entry.get("response_headers") or {}
    status = entry.get("status_code")
    resp_body = entry.get("response_body", "") or ""
    try:
        view = host.query_one(resp_viewer_id, HttpView)
        if status is not None:
            headers_text = "\r\n".join(
                f"{k}: {v}" for k, v in (resp_headers if isinstance(resp_headers, dict) else {}).items()
            )
            raw = f"HTTP/1.1 {status}\r\n{headers_text}\r\n\r\n{resp_body}"
            view.load_raw_http(raw)
        else:
            view.load_raw_http("(no response)")
    except Exception:
        # Same asymmetry as with the request: the response panel keeps a foreign one.
        logger.warning("proxy: %s response panel not filled for entry %s", kind, entry_id, exc_info=True)

    if inspector_id is None:
        return
    try:
        panel = host.query_one(inspector_id, InspectorPanel)
        parsed_resp_for_inspector = None
        if status is not None:
            parsed_resp_for_inspector = ParsedResponse(
                status=status,
                headers=resp_headers if isinstance(resp_headers, dict) else {},
                body=resp_body,
            )
        panel.load(parsed_req, parsed_resp_for_inspector)
    except Exception:
        # The inspector shows the analysis of the previous row — with the panel open
        # that is outright misleading.
        logger.warning("proxy: inspector not loaded for entry %s", entry_id, exc_info=True)
