"""History-row actions and context menu of the Proxy screen.

Extracted from `ProxyScreen` (ARCH-PROXY-2): context menu wiring, send/copy/
save/delete actions, scope toggle for a selected row, and mark/comment edits.
The screen keeps thin delegates (Textual name-based handlers stay on the
widget class) and all host lookups are dynamic so monkeypatch seams keep
working. Behaviour, log messages and worker calls are unchanged.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse

from textual.css.query import NoMatches
from textual.widgets import TabbedContent

from pentool.core.logging import get_logger
from pentool.tui.messages import SendHostToScanner, SendToIntruder, SendToRepeater, SendToTarget, SyncScopeToTarget
from pentool.tui.widgets.proxy_data_table import ProxyDataTable as DataTable
from pentool.tui.widgets.proxy_filter_bar import ProxyFilterBar
from pentool.tui.widgets.request_editor import HttpView
from pentool.tui.widgets.toolbar_button import ToolbarButton

logger = get_logger(__name__)

# IDs of containers belonging to text panels (Request/Response)
TEXT_PANEL_IDS = frozenset(
    {
        "req-panel",
        "resp-panel",
        "ws-req-panel",
        "ws-resp-panel",
        "req-editor",
        "resp-viewer",
        "ws-req-editor",
        "ws-resp-viewer",
        "intercept-editor",
        "intercept-sent-req",
        "intercept-resp-viewer",
        "intercept-req-area",
        "intercept-sent-panel",
        "intercept-resp-panel",
        # internal HttpView widgets
        "http-headers",
        "http-body",
    }
)

# ── Colors available for marking requests ─────────────────────────────────────

COLOR_OPTIONS: list[tuple[str, str]] = [
    ("🔴 Red", "red"),
    ("🟠 Orange", "orange"),
    ("🟡 Yellow", "yellow"),
    ("🟢 Green", "green"),
    ("🔵 Blue", "blue"),
    ("🟣 Purple", "purple"),
    ("⬜ Clear", ""),
]


def raw_request_from_entry(entry: dict) -> str:
    """Rebuild a request line + headers + body from a stored history row.

    Used when the detail panel is empty: the row is selected, the data is in the database,
    and refusing to copy it because a widget has no text was the whole bug.
    """
    method = str(entry.get("method") or "GET").upper()
    parsed = urlparse(str(entry.get("url") or ""))
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    headers = entry.get("request_headers") or {}
    if not isinstance(headers, dict):
        headers = {}
    lines = [f"{method} {path} HTTP/1.1"]
    if parsed.netloc and not any(name.lower() == "host" for name in headers):
        lines.append(f"Host: {parsed.netloc}")
    lines.extend(f"{name}: {value}" for name, value in headers.items())
    body = entry.get("request_body") or ""
    return "\r\n".join(lines) + "\r\n\r\n" + str(body)


# ── Row actions (send / copy / save / delete) ─────────────────────────────────


def show_context_menu_at_cursor(host: Any) -> None:
    try:
        table = host.query_one("#request-list", DataTable)
        r = table.region
        x = r.x + 2
        y = r.y + 1 + table.cursor_row
    except NoMatches as exc:
        # The menu opens in the corner instead of at the row — noticeable, but
        # without the log entry the cause cannot be reconstructed.
        logger.debug("proxy: context menu position unknown, using default: %s", exc)
        x, y = 10, 5
    host._open_context_menu(x, y)


def action_send_to_repeater(host: Any) -> None:
    if host._selected_req_id is None:
        return
    host.run_worker(host._do_send_to("repeater"))


def action_copy_url(host: Any) -> None:
    """Copy selected request URL to clipboard."""
    host._copy_selected_url()


def action_open_in_browser(host: Any) -> None:
    """Open selected URL in Lightpanda viewer."""
    logger.info("action_open_in_browser: req_id=%s", host._selected_req_id)
    try:
        host._open_in_lightpanda()
    except Exception as exc:
        logger.error("action_open_in_browser crashed: %s", exc, exc_info=True)


def action_context_menu(host: Any) -> None:
    """Show context menu for selected row."""
    host._show_context_menu_at_cursor()


def action_send_to_scanner(host: Any) -> None:
    """Send selected request to Scanner."""
    selected_host = host._get_selected_host_sync()
    if selected_host:
        host.app.post_message(SendHostToScanner(selected_host))


def action_hide_detail(host: Any) -> None:
    """Hide/close the request inspector detail panel."""
    host.action_toggle_inspector()


def send_to_intruder(host: Any) -> None:
    if host._selected_req_id is None:
        return
    host.run_worker(host._do_send_to("intruder"))


async def do_send_to(host: Any, target: str) -> None:
    if host._proxy_service is None or not host._proxy_service.is_storage_ready() or host._selected_req_id is None:
        return
    entry = await host._proxy_service.get_full_entry(host._selected_req_id)
    if entry is None:
        return
    from pentool.utils.parser import ParsedRequest, build_http_request

    parsed = ParsedRequest(
        method=entry.get("method", "GET"),
        url=entry.get("url", ""),
        headers=entry.get("request_headers") or {},
        body=entry.get("request_body", "") or "",
    )
    raw = build_http_request(parsed)
    host._auto_add_host_to_target(parsed.url)
    if target == "repeater":
        host.app.post_message(SendToRepeater(raw))
    elif target == "intruder":
        host.app.post_message(SendToIntruder(raw))


def auto_add_host_to_target(host: Any, url: str) -> None:
    """Automatically add the host from a URL to the Target sitemap."""
    try:
        from pentool.utils.parser import ParsedRequest

        parsed = ParsedRequest(method="GET", url=url, headers={}, body="")
        host.app.post_message(SendToTarget(parsed))  # type: ignore[attr-defined]
    except Exception as exc:
        # The host never reached the sitemap — the user does not expect it and
        # will not see it either; the log entry explains why Target is empty.
        logger.debug("proxy: host not auto-added to Target: %s", exc, exc_info=True)


def open_in_lightpanda(host: Any) -> None:
    """Open selected URL in Lightpanda viewer modal."""
    if host._selected_req_id is None:
        return
    host.run_worker(host._do_lightpanda())


async def do_lightpanda(host: Any) -> None:
    parsed = await host._get_selected_parsed()
    if parsed is None or not parsed.url:
        return
    from pentool.tui.dialogs.lightpanda_viewer import LightpandaViewer

    host.app.push_screen(LightpandaViewer(parsed.url))


def copy_selected_url(host: Any) -> None:
    if host._selected_req_id is None:
        return
    host.run_worker(host._do_copy_url())


async def do_copy_url(host: Any) -> None:
    parsed = await host._get_selected_parsed()
    if parsed is None:
        return
    from pentool.utils.copy_as import copy_to_clipboard

    ok = copy_to_clipboard(parsed.url)
    if ok:
        host.notify_user("URL copied", timeout=2)
    else:
        host.notify_user("Could not copy to clipboard", severity="warning", timeout=3)


async def get_selected_parsed(host: Any) -> Any:
    if host._selected_req_id is None or host._proxy_service is None or not host._proxy_service.is_storage_ready():
        return None
    entry = await host._proxy_service.get_full_entry(host._selected_req_id)
    if entry is None:
        return None
    from pentool.utils.parser import ParsedRequest

    return ParsedRequest(
        method=entry.get("method", "GET"),
        url=entry.get("url", ""),
        headers=entry.get("request_headers") or {},
        body=entry.get("request_body", "") or "",
    )


def copy_as(host: Any, action: str) -> None:
    host.run_worker(host._do_copy_as(action))


async def do_copy_as(host: Any, action: str) -> None:
    parsed = await host._get_selected_parsed()
    if parsed is None:
        return
    from pentool.utils.copy_as import (
        copy_as_curl,
        copy_as_fetch,
        copy_as_ffuf,
        copy_as_jwt_tool,
        copy_as_nmap,
        copy_as_sqlmap,
        copy_to_clipboard,
    )

    if action == "copy_curl":
        text, label = copy_as_curl(parsed), "curl"
    elif action == "copy_fetch":
        text, label = copy_as_fetch(parsed), "fetch()"
    elif action == "copy_ffuf":
        text, label = copy_as_ffuf(parsed), "ffuf"
    elif action == "copy_sqlmap":
        text, label = copy_as_sqlmap(parsed), "sqlmap"
    elif action == "copy_nmap":
        text, label = copy_as_nmap(parsed), "nmap"
    elif action == "copy_jwt":
        text, label = copy_as_jwt_tool(parsed), "jwt_tool"
    else:
        return
    ok = copy_to_clipboard(text)
    if ok:
        host.notify_user(f"Copied as {label}", timeout=2)
    else:
        host.notify_user(f"Clipboard unavailable. {label}:\n{text[:80]}", severity="warning", timeout=5)


def open_in_browser(host: Any) -> None:
    host.run_worker(host._do_open_in_browser())


async def do_open_in_browser(host: Any) -> None:
    parsed = await host._get_selected_parsed()
    if parsed is None:
        return
    from pentool.utils.copy_as import open_in_browser as _open_in_browser

    url = parsed.url
    if url:
        _open_in_browser(url)
        host.notify_user(f"Opening: {url[:60]}", timeout=2)


def save_request_txt(host: Any) -> None:
    host.run_worker(host._do_save_request_txt())


async def do_save_request_txt(host: Any) -> None:
    parsed = await host._get_selected_parsed()
    if parsed is None:
        host.notify_user("No request selected", severity="warning", timeout=3)
        return
    from pentool.utils.copy_as import save_request_txt as _save_request_txt

    path = os.path.expanduser("~/request.txt")
    try:
        _save_request_txt(parsed, path)
        host.notify_user(f"Saved to {path}", timeout=3)
    except Exception as exc:
        # The notification shows the reason to the user, but the journal never
        # had it — and the journal is what people read to find "where did it save".
        logger.warning("proxy: request not saved to file", exc_info=True)
        host.notify_user(f"Save failed: {exc}", severity="error", timeout=4)


def delete_selected_request(host: Any) -> None:
    host.run_worker(host._do_delete_selected())


async def do_delete_selected(host: Any) -> None:
    if host._selected_req_id is None or host._proxy_service is None:
        return
    try:
        await host._proxy_service.delete_request(host._selected_req_id)
        host._selected_req_id = None
        await host._reload_table(host._http.filters)
    except Exception as exc:
        logger.error("Delete failed: %s", exc, exc_info=True)


# ── Context menu and event wiring ─────────────────────────────────────────────


def is_in_text_panel(host: Any, widget: Any) -> bool:
    """Check whether the widget or one of its ancestors is a text panel."""
    try:
        from pentool.tui.widgets.request_editor import HttpView as _HttpView

        node = widget
        while node is not None and node is not host:
            nid = getattr(node, "id", None) or ""
            if nid in TEXT_PANEL_IDS:
                return True
            # HttpView is always a text panel
            if isinstance(node, _HttpView):
                return True
            node = getattr(node, "parent", None)
    except Exception as exc:
        # False means "not a text editor" — so the hotkey goes to the widget
        # instead of typing a character.
        logger.debug("proxy: _is_in_text_panel failed: %s", exc, exc_info=True)
    return False


def on_proxy_data_table_context_menu_request(host: Any, event: Any) -> None:
    """Context menu for the HTTP History row under the pointer (Ctrl+click / right-click)."""
    try:
        table = host.query_one("#request-list", DataTable)
        cursor_row = table.cursor_row
        if 0 <= cursor_row < len(host._http.rows):
            host._selected_req_id = host._http.rows[cursor_row].get("id")
    except NoMatches as exc:
        # The menu opens, but its actions will be applied to the wrong row —
        # not the one the user clicked: the table is not in the tree (the
        # history tab is not mounted).
        logger.debug("proxy: cursor row not resolved for context menu: %s", exc)
    host._open_context_menu(event.screen_x, event.screen_y)


def on_base_http_widget_context_menu_request(host: Any, event: Any) -> None:
    """Ctrl+click / right-click on any _BaseHttpWidget → context menu."""
    host.cm_open_text_menu(event.screen_x, event.screen_y)


def on_mouse_down(host: Any, event: Any) -> None:
    # Right-click (button=3) or Ctrl+left — context menu
    if not ((event.button == 3) or (event.button == 1 and event.ctrl)):
        return

    widget = event.widget

    if host._is_in_text_panel(widget):
        # Click in Request / Response area → text menu
        host.cm_open_text_menu(event.screen_x, event.screen_y)
        event.stop()
        return

    # Click in DataTable (#request-list) — handled via
    # on_proxy_data_table_context_menu_request, so here
    # we only open the menu if the event did NOT come from the table
    try:
        table = host.query_one("#request-list", DataTable)
        node = widget
        while node is not None:
            if node is table:
                # This event is from DataTable — ignore it (ContextMenuRequest handles it)
                return
            node = getattr(node, "parent", None)
    except NoMatches as exc:
        # Could not tell whose click this was — the menu opens as a table menu
        # even over a text panel. `NoMatches` — the table is not in the tree.
        logger.debug("proxy: click source not resolved: %s", exc)
    # Click outside text panel and DataTable — open the table context menu
    host._open_context_menu(event.screen_x, event.screen_y)
    event.stop()


def on_click(host: Any, event: Any) -> None:
    # Double-click — load details into Request/Response panels
    if event.chain == 2:
        try:
            table = host.query_one("#request-list", DataTable)
            host._select_row(table.cursor_row)
        except NoMatches as exc:
            # Double-clicking a row opened nothing: the user will try again and
            # it will look like a hang. The cause — the table is not in the tree,
            # i.e. the History tab is not mounted.
            logger.debug("proxy: double-click did not open row details: %s", exc)


def open_context_menu(host: Any, x: int, y: int) -> None:
    """Context menu for a row in the HTTP History table."""
    selected_host = host._get_selected_host_sync()
    proxy = host._get_proxy()
    in_scope = proxy.is_in_scope(selected_host) if (proxy and selected_host) else False
    scope_is_empty = not bool(proxy.scope) if proxy else True

    items = [
        ("send_repeater", "Send to Repeater"),
        ("send_intruder", "Send to Intruder"),
        ("send_scanner", "Send to Scanner"),
        ("-", ""),
        ("mark_req", "Mark color"),
        ("edit_comment", "View/Edit Comment"),
        ("-", ""),
    ]
    if selected_host and not in_scope:
        items.append(("add_scope", f"Add {selected_host} to Scope"))
    elif selected_host and in_scope and not scope_is_empty:
        items.append(("remove_scope", f"Remove {selected_host} from Scope"))
    else:
        items.append(("add_scope", "Add to Scope"))
    items += [
        ("-", ""),
        ("delete_req", "Delete"),
    ]

    host.app.show_context_menu(items, x, y, callback=host._on_ctx_action)


# ── RequestContextMenuMixin impl ──────────────────────────────────────────────


def cm_get_raw_request(host: Any) -> str:
    """Raw HTTP of the selected request, whichever history tab is in front.

    Two sources, in order: the drawn panel (what the user sees) and the selected
    entry's stored fields. The panel lookup used to go straight to `#http-body`, a
    textarea id from before the cards refactor — it raised `NoMatches` for every row,
    so "Copy as …" and "Send to …" answered **"No request"** on a perfectly good
    selection. The panel's own `get_text()` is the supported way in.
    """
    for panel_id in ("#req-editor", "#ws-req-editor"):
        try:
            view = host.query_one(panel_id, HttpView)
        except NoMatches as exc:
            # That history tab was never opened in this run — the other one may be it.
            logger.debug("proxy: detail panel %s not mounted: %s", panel_id, exc)
            continue
        if not view.content_mounted:
            continue
        text = view.get_text()
        if text.strip():
            return text
    if host._rendered_entry:
        return raw_request_from_entry(host._rendered_entry)
    return ""


def get_selected_host_sync(host: Any) -> str:
    """Synchronously get the host of the selected request from the cache."""
    # First search by cursor_row (more up-to-date than _selected_req_id)
    try:
        table = host.query_one("#request-list", DataTable)
        row_idx = table.cursor_row
        if 0 <= row_idx < len(host._http.rows):
            selected_host = str(host._http.rows[row_idx].get("host", ""))
            if selected_host:
                return selected_host
    except Exception as exc:
        # There is a fallback by _selected_req_id below — silence here would
        # hide that the primary path stopped working.
        logger.debug("proxy: host by cursor row unavailable: %s", exc, exc_info=True)
    # Fallback — look up by _selected_req_id
    if host._selected_req_id is None or not host._http.rows:
        return ""
    for row in host._http.rows:
        if row.get("id") == host._selected_req_id:
            return str(row.get("host", ""))
    return ""


def on_ctx_action(host: Any, action: str) -> None:
    if action == "send_repeater":
        host.action_send_to_repeater()
    elif action == "send_intruder":
        host._send_to_intruder()
    elif action == "send_decoder":
        host.app.action_switch_module("decoder")  # type: ignore[attr-defined]
    elif action == "send_scanner":
        selected_host = host._get_selected_host_sync()
        if selected_host:
            host.app.post_message(SendHostToScanner(selected_host))
    elif action == "mark_req":
        host._mark_dialog()
    elif action == "edit_comment":
        host._comment_dialog()
    elif action == "add_scope":
        host._scope_action_for_selected(add=True)
    elif action == "remove_scope":
        host._scope_action_for_selected(add=False)
    elif action in ("copy_curl", "copy_ffuf", "copy_sqlmap", "copy_nmap", "copy_jwt"):
        host._copy_as(action)
    elif action == "save_req_txt":
        host._save_request_txt()
    elif action == "delete_req":
        host._delete_selected_request()


def scope_action_for_selected(host: Any, add: bool) -> None:
    """Add or remove the selected request's host from scope."""
    if host._selected_req_id is None:
        return
    host.run_worker(host._do_scope_action(add))


async def do_scope_action(host: Any, add: bool) -> None:
    if host._proxy_service is None or not host._proxy_service.is_storage_ready() or host._selected_req_id is None:
        return
    entry = await host._proxy_service.get_full_entry(host._selected_req_id)
    if entry is None:
        return
    url = entry.get("url", "")
    try:
        selected_host = urlparse(url).netloc or urlparse(url).path.split("/")[0]
    except Exception:
        logger.debug("_do_scope_action: URL not parsed, using raw value: %s", url, exc_info=True)
        selected_host = url
    if not selected_host:
        return
    proxy = host._get_proxy()
    if proxy is None:
        return
    scope = list(proxy.scope)
    if add:
        if selected_host not in scope:
            scope.append(selected_host)
            proxy.set_scope(scope)
            host.notify_user(f"★ {selected_host} added to scope", severity="information", timeout=2)
            host._sync_target_host_scope(selected_host, True)
        else:
            host.notify_user(f"{selected_host} is already in scope", timeout=2)
    else:
        if selected_host in scope:
            scope.remove(selected_host)
            proxy.set_scope(scope)
            host.notify_user(f"{selected_host} removed from scope", severity="information", timeout=2)
            host._sync_target_host_scope(selected_host, False)
        else:
            host.notify_user(f"{selected_host} is not in scope", timeout=2)
    # Persist per-project (DB) so it survives a project switch, plus
    # mirror into the global Config as the last-used fallback — same
    # two writes as action_open_scope._apply.
    await host._save_scope_setting(list(proxy.scope))
    try:
        from pentool.core.config import get_config

        cfg = get_config()
        cfg.scope = list(proxy.scope)
        cfg.save()
    except Exception as e:
        logger.warning("_do_scope_action: failed to save scope to config: %s", e, exc_info=True)
    # Update ★ Scope button state in FilterBar
    try:
        st = host.query_one("#filter-bar", ProxyFilterBar).query_one("#fb-scope", ToolbarButton)
        if scope:
            st.remove_class("disabled")
        else:
            st.add_class("disabled")
    except Exception as exc:
        # The Scope button will diverge from the real host list: the host was
        # just added, yet the button still reads "unavailable".
        logger.debug("proxy: scope button not synced after action: %s", exc, exc_info=True)


def sync_target_host_scope(host: Any, selected_host: str, in_scope: bool) -> None:
    host.app.post_message(SyncScopeToTarget(selected_host, in_scope))  # type: ignore[attr-defined]


# ── Mark and comment wiring ───────────────────────────────────────────────────


def mark_dialog(host: Any) -> None:
    """Show color picker for the selected request.

    Variant A: color IS the tag — picking a color writes both `color`
    and `tags` (tag name == color name) in one action, so the mark can
    be filtered on (ColorFilterDots in FilterBar) and shown as a dot.
    """
    req_id = host._selected_req_id
    if not req_id:
        return
    from pentool.tui.dialogs.color_pick import ColorPickScreen

    def _on_color(color: str | None) -> None:
        if color is not None:
            host.run_worker(host._mark_request(req_id, color))

    host.app.push_screen(ColorPickScreen(), _on_color)


async def mark_request(host: Any, request_id: int, color: str) -> None:
    """Set color mark for request — color is written to BOTH `color`
    and `tags` columns so it doubles as a filterable tag (variant A).
    """
    try:
        if host._proxy_service:
            await host._proxy_service.update_color(request_id, color)
            # Color IS the tag: replace any previous color-tag with the
            # new one, keeping the color name as the sole tag value.
            await host._proxy_service.update_tags(request_id, color)
            label = next((name for name, value in COLOR_OPTIONS if value == color), color)
            msg = f"Marked: {label}" if color else "Mark cleared"
            host.notify(msg, timeout=2)
            # Update cache
            for row in host._http.rows:
                if row.get("id") == request_id:
                    row["color"] = color
                    row["tags"] = color
                    break
            # Visual update: rebuild table to show color dot in Host column
            await host._reload_table(host._http.filters)
    except Exception as exc:
        logger.error("Failed to mark request: %s", exc, exc_info=True)


def comment_dialog(host: Any, initial_comment: str | None = None) -> None:
    """Show comment edit modal (on-demand, context-menu or click).

    Picks the correct req_id depending on the active tab:
    - HTTP History tab → self._selected_req_id
    - WS History tab   → self._selected_ws_req_id
    """
    tabs = host.query_one(TabbedContent)
    req_id = host._selected_ws_req_id if tabs.active == "tab-ws-history" else host._selected_req_id
    if not req_id:
        return
    from pentool.tui.dialogs.comment_dialog import CommentDialog

    initial_comment = initial_comment if initial_comment is not None else host._current_comment

    def _on_comment(comment: str | None) -> None:
        if comment is not None:
            host.run_worker(host._save_comment(req_id, comment))

    host.app.push_screen(CommentDialog(initial_comment), _on_comment)


async def save_comment(host: Any, request_id: int, comment: str) -> None:
    """Save comment to database."""
    try:
        if host._proxy_service:
            await host._proxy_service.update_comment(request_id, comment)
        logger.info("PROXY: Comment saved for request %d", request_id)
        if request_id == host._selected_req_id:
            host._current_comment = comment
        # Keep cache in sync so the list-row indicator (💬) updates
        # immediately, same as _mark_request does for color/tags.
        for row in host._http.rows:
            if row.get("id") == request_id:
                row["comment"] = comment
                break
        # Visual update: rebuild table so the 💬 marker in Host shows up
        # right away instead of only after the next reload/restart.
        await host._reload_table(host._http.filters)
        host.notify_user("Comment saved" if comment else "Comment cleared", timeout=2)
    except Exception:
        logger.error("proxy: comment not saved", exc_info=True)


def on_context_menu_item_selected(host: Any, event: Any) -> None:
    host._on_ctx_action(event.action)
