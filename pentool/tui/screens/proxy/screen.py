"""Full-featured proxy server screen."""

from __future__ import annotations

import json
import time
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import Label, Static, TabbedContent, TabPane

from pentool.api.proxy_api import InterceptedRequest, MatchReplaceRule
from pentool.collections.filter_predicate import FilterSpec
from pentool.core.logging import get_logger
from pentool.services.proxy_service import ProxyService
from pentool.tui.header import HeaderAction, HeaderSpec, HeaderTab
from pentool.tui.hotkeys.defaults import PROXY_BINDINGS
from pentool.tui.markup import esc
from pentool.tui.mixins.content_clipboard_mixin import ContentClipboardMixin
from pentool.tui.mixins.request_context_menu import RequestContextMenuMixin
from pentool.tui.screens.module_screen import ModuleScreen
from pentool.tui.screens.proxy import history_actions, history_pipeline
from pentool.tui.screens.proxy.history_tab import HistoryTab
from pentool.tui.widgets.content_panel import ContentPanel
from pentool.tui.widgets.context_menu import ContextMenu
from pentool.tui.widgets.data_table_mixins import SortableTableMixin
from pentool.tui.widgets.inspector_panel import InspectorPanel
from pentool.tui.widgets.intercept import InterceptMixin
from pentool.tui.widgets.proxy_data_table import ProxyDataTable
from pentool.tui.widgets.proxy_filter_bar import ProxyFilterBar as FilterBar
from pentool.tui.widgets.proxy_filter_bar import WsFilterBar
from pentool.tui.widgets.proxy_helpers import COL_NAMES as _COL_NAMES
from pentool.tui.widgets.proxy_helpers import make_empty_table as _make_empty_table
from pentool.tui.widgets.proxy_helpers import rows_to_arrow as _rows_to_arrow
from pentool.tui.widgets.request_editor import HttpView
from pentool.tui.widgets.resizable import ResizableColumn, ResizableRow
from pentool.tui.widgets.table_factory import make_table
from pentool.tui.widgets.toolbar_button import ToolbarButton

logger = get_logger(__name__)

_CSS = (Path(__file__).parent / "screen.tcss").read_text(encoding="utf-8")

# Page size for HTTP History: initial load + each "scroll up to load more" page.
# Matches ProxyService.get_history()'s default limit — the full history lives
# in SQLite (HttpStorage), this only bounds how much is materialized in the
# TUI table/rows_cache at once.
_HISTORY_PAGE_SIZE = 300

# HTTP-history table Arrow/row helpers (_make_empty_table, _rows_to_arrow,
# _row_to_record, _COL_NAMES) moved to tui/widgets/proxy_helpers.py (Stage 6) —
# imported at the top of this module under the same names.

DataTable = ProxyDataTable


class _LazyTabBody(Vertical):
    """Container that composes one sub-tab's body on demand.

    A sub-tab builder is an ordinary `compose()`-style generator (it uses
    `with Horizontal(...)` blocks), so it can only run inside a widget's own
    compose pass. Mounting the container is what triggers that pass — see
    `ProxyScreen._populate_tab`.
    """

    def __init__(self, builder, **kwargs) -> None:  # noqa: ANN001 - callable generator
        super().__init__(**kwargs)
        self._builder = builder

    def compose(self) -> ComposeResult:
        yield from self._builder()


def _raw_request_from_entry(entry: dict) -> str:
    """Rebuild a request line + headers + body from a stored history row."""
    return history_actions.raw_request_from_entry(entry)


class ProxyScreen(
    ContentClipboardMixin,
    SortableTableMixin,
    RequestContextMenuMixin,
    InterceptMixin,
    ModuleScreen,
):
    """Full Proxy module screen."""

    DEFAULT_CSS = _CSS

    BINDINGS = PROXY_BINDINGS

    # For test compatibility (test_stage8_5)
    _COL_LABELS = ["ID", "Mth", "URL", "St", "Size"]

    # ── RequestContextMenuMixin config (text panel) ───────────────────────────
    _cm_show_nmap = True
    _cm_show_send_intruder = True
    _cm_show_send_scanner = True
    _cm_show_send_decoder = True
    _cm_show_send_comparer = True
    _cm_show_export_md = True
    _cm_show_export_html = True

    def __init__(self, proxy_service: ProxyService | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self._proxy_service: ProxyService | None = proxy_service
        self._selected_req_id: int | None = None
        #: Last entry painted into the detail panes — the fallback source for the
        #: context menu when the panel has no text (see `_cm_get_raw_request`).
        self._rendered_entry: dict | None = None
        # WebSocket-history selection is tracked separately from the HTTP one.
        # The two tables share no id space (WS rows come from a different
        # storage key), so reusing _selected_req_id for the WS guard made every
        # WS load either silently drop (ids rarely match) or — worse — apply a
        # stale entry when numeric ids collided. Keep a distinct value.
        self._selected_ws_req_id: int | None = None
        # Rows, paging, counters and sort state of the two history tables live in one
        # object each (`history_tab.HistoryTab`): they were field-pairs here, and the
        # copies drifted three times. `rows` is kept in DISPLAY order — oldest first
        # (top), newest last (bottom) — so live requests append at the end instead of
        # requiring a prepend plus a full backend rebuild.
        self._http = HistoryTab("http", self._HISTORY_VIEWS["http"])
        self._ws = HistoryTab("ws", self._HISTORY_VIEWS["ws"])
        self._inspector_visible: bool = False
        self._pending_req_ids: dict[str, int] = {}
        self._pending_req_ids_ts: dict[str, float] = {}  # BUG-C: timestamps for periodic cleanup
        #: Requests the user dropped whose capture row was not resolved yet; the
        #: next _store_request deletes the row as soon as the INSERT returns.
        self._dropped_req_ids: set[str] = set()
        self._intercept_req: InterceptedRequest | None = None
        self._intercept_pending: list[InterceptedRequest] = []
        #: Sub-tab whose body is currently mounted as the "spare" one (lazy
        #: sub-tabs keep the visible pane plus this one, see `_switch_tab_body`).
        self._previous_tab: str = ""
        #: "starting"/"stopping" while the proxy is coming up or going down; the
        #: header shows a spinner-ish label instead of the plain state then.
        self._proxy_transition: str = ""
        self._intercept_show_special_chars: bool = False
        self._intercept_raw_full: str = ""
        #: Immutable raw of the displayed request — the baseline action_forward compares
        #: against to tell an edited request from an untouched one (never touched by the
        #: Special-chars toggle).
        self._intercept_original_raw: str = ""
        #: True only when the Intercept editor currently holds `_intercept_raw_full` for
        #: the waiting request; the lazy Intercept body mounts after the first capture, so
        #: until then the editor may hold the placeholder or a previous request.
        self._intercept_editor_synced: bool = False
        # Adaptive debounce for live rows: under light traffic (≤5 rows/burst) the
        # table is repainted quickly; under heavy traffic the flush is postponed so
        # the main loop is not flooded with add_rows()/scroll_end(). The queue itself
        # and its timer handle belong to the HistoryTab of that table.
        self._append_debounce_fast = 0.2
        self._append_debounce_slow = 0.8
        self._append_debounce_heavy = 0.8
        self._append_burst_count = 0
        self._last_append_burst_ts = 0.0
        # Debounce full reloads while a filter is active: each live request
        # used to trigger a full `_reload_table(filters)` (COUNT + SELECT +
        # Arrow rebuild + refresh) in the main loop. Under dense background
        # traffic with 1000s of rows this starved the Textual renderer and
        # froze the UI for many seconds. Now a filter reload is coalesced to at
        # most one per _FILTER_RELOAD_DEBOUNCE_S window.
        self._filter_reload_pending: bool = False
        self._filter_reload_timer = None  # textual Timer handle (set_timer), see _schedule_filter_reload
        self._current_comment: str = ""  # comment of the currently-selected row (for the Comment dialog)
        # Comments filter moved to ProxyFilterBar as #fb-comments toggle
        # Debounce: delay _load_row_details so rapid cursor movement (RowHighlighted
        # firing on every pixel of mouse travel + programmatic scroll_end from live
        # traffic) doesn't flood the main loop with SQLite workers. Only the LAST
        # highlight within the window triggers a load.
        self._highlight_debounce_handle = None

    def _compose_intercept_tab(self) -> ComposeResult:
        """Children of the ``tab-intercept`` pane (the pane is created by `compose`).

        Mounted lazily by `_populate_tab()` the first time the sub-tab is shown.
        """
        # Forward / Drop / Special are header buttons now (row 2, left side):
        # they are actions of this sub-tab, so they belong to the header spec
        # rather than to the panel. Only the hint stays here.
        yield Label("(enable Intercept to capture requests)", id="intercept-hint")
        # Column: request on top, sent/response below; inside the bottom row the sent
        # request and the response sit side by side. The wrappers place the dividers.
        with ResizableColumn(id="intercept-split"):
            with Vertical(id="intercept-req-area"):
                yield ContentPanel(
                    "Intercept",
                    widget_type="textarea",
                    initial_text="(No requests waiting for intercept)",
                    role="request-with-format",
                    id="intercept-panel",
                    classes="card",
                )
            with ResizableRow(id="intercept-bottom-area"):
                with Vertical(id="intercept-sent-panel", classes="card"):
                    yield HttpView("Sent Request", id="intercept-sent-req")
                with Vertical(id="intercept-resp-panel", classes="card"):
                    yield HttpView("Response", id="intercept-resp-viewer")

    def _compose_history_tab(self) -> ComposeResult:
        """Children of the ``tab-http-history`` pane (the pane is created by `compose`).

        Mounted lazily by `_populate_tab()` the first time the sub-tab is shown.
        """
        with Horizontal(id="body"):
            with Vertical(id="main-panel"):
                # One card for the whole tab: filters, table and the
                # request/response split live inside it, separated by the resize
                # handles instead of by gaps between separate cards.
                with Vertical(id="history-body", classes="card"):
                    yield FilterBar(id="filter-bar")
                    # Column: the table above, the request/response split below (a row).
                    with ResizableColumn(id="history-split"):
                        with Vertical(id="table-area"):
                            yield make_table(
                                _COL_NAMES,
                                table_id="request-list",
                                widths=[5, 24, 8, 24, 6, 8, 8],
                                initial_table=_make_empty_table(),
                                table_class=ProxyDataTable,
                            )
                            yield Static("", id="history-count", classes="history-count")
                        with ResizableRow(id="detail-area"):
                            with Vertical(id="req-panel", classes="card"):
                                yield HttpView("Request", id="req-editor")
                            with Vertical(id="resp-panel", classes="card"):
                                yield HttpView("Response", id="resp-viewer")
            yield InspectorPanel(id="inspector-panel")

    def _compose_ws_tab(self) -> ComposeResult:
        """Children of the ``tab-ws-history`` pane (the pane is created by `compose`).

        Mounted lazily by `_populate_tab()` the first time the sub-tab is shown.
        """
        with Horizontal(id="ws-body"):
            with Vertical(id="ws-main-panel"):
                # Two nested wrappers: the outer splits the history card from the
                # messages log, the inner splits table from request/response details.
                with ResizableColumn(id="ws-split"):
                    with Vertical(id="ws-history-body", classes="card"):
                        # Same thin dashed block as the HTTP tab (owner request).
                        yield Vertical(
                            WsFilterBar(id="ws-filter-bar"),
                            id="ws-filter-card",
                            classes="history-filters",
                        )
                        with ResizableColumn(id="ws-history-split"):
                            with Vertical(id="ws-table-area"):
                                yield make_table(
                                    _COL_NAMES,
                                    table_id="ws-request-list",
                                    widths=[5, 24, 8, 24, 6, 8, 8],
                                    initial_table=_make_empty_table(),
                                    table_class=ProxyDataTable,
                                )
                                yield Static("", id="ws-history-count", classes="history-count")
                            with ResizableRow(id="ws-detail-area"):
                                with Vertical(id="ws-req-panel", classes="card"):
                                    yield HttpView("Request", id="ws-req-editor")
                                with Vertical(id="ws-resp-panel", classes="card"):
                                    yield HttpView("Response", id="ws-resp-viewer")
                    with Vertical(id="ws-messages-area"):
                        yield ContentPanel(
                            "WebSocket Messages",
                            widget_type="richlog",
                            wrap=True,
                            max_lines=1000,
                            role="log",
                            id="ws-msg-panel",
                            classes="card",
                        )

    def compose(self) -> ComposeResult:
        # The module toolbar (proxy / intercept / skip / M&R / clear) lives in the
        # app's module header now: content occupies the full width and every
        # module reads the same (see `pentool/tui/header.py` and
        # `header_spec()` below). The sub-tab strip is drawn there too — its own
        # `ContentTabs` row is hidden in screen.tcss, so tabs exist once.
        #
        # Panes start **empty**: a sub-tab's body is mounted the first time the
        # tab is shown (`_populate_tab`). Building all three here put 126 widgets
        # in the tree (28 + 47 + 51) while the user looks at one tab, and every
        # hidden widget took part in the layout/render sweep of each action.
        with TabbedContent(initial="tab-http-history", id="proxy-subtabs"):
            for tab_id, title in self._subtab_ids():
                yield TabPane(title, id=tab_id)

    # ── Lazy sub-tabs ─────────────────────────────────────────────────────
    _TAB_BUILDERS = {
        "tab-intercept": "_compose_intercept_tab",
        "tab-http-history": "_compose_history_tab",
        "tab-ws-history": "_compose_ws_tab",
    }

    async def _populate_tab(self, tab_id: str) -> None:
        """Mount *tab_id*'s body if the pane is still empty."""
        if tab_id not in self._TAB_BUILDERS:
            return
        try:
            pane = self.query_one(f"#{tab_id}", TabPane)
        except NoMatches as exc:
            logger.debug("proxy: sub-tab %s not mounted yet: %s", tab_id, exc)
            return
        if pane.children:
            return
        builder = getattr(self, self._TAB_BUILDERS[tab_id])
        if tab_id == "tab-intercept":
            # A fresh Intercept body starts with the placeholder: the editor is no
            # longer synced with any waiting request until the mount hook repaints it.
            self._intercept_editor_synced = False
        try:
            # The builder is a `compose()`-style generator (`with Horizontal(...)`
            # blocks and all). It can only run inside a widget's own compose pass,
            # so the body gets a container that composes it — `mount_all` outside
            # of compose raises `IndexError` on Textual's `_compose_stacks`.
            await pane.mount(_LazyTabBody(builder, id=f"{tab_id}-body"))
        except Exception:
            # A half-built tab is unusable: report loudly, the pane stays empty
            # and the next tab switch retries.
            logger.exception("proxy: sub-tab %s body not mounted", tab_id)
            return
        self._after_tab_mounted(tab_id)

    def _after_tab_mounted(self, tab_id: str) -> None:
        """Fill a freshly built sub-tab with data (its widgets just appeared)."""
        self.call_after_refresh(self._refresh_tab_data, tab_id)
        self.call_after_refresh(self._settle_tab_body, tab_id)

    def _settle_tab_body(self, tab_id: str, attempts: int = 4) -> None:
        """Re-layout a freshly mounted sub-tab body and repaint every block.

        A body can be mounted while its pane is still being revealed, so Textual
        laid it out at a zero size and only the part that later invalidates is
        painted — the first open showed the top of the tab and nothing below it
        (the same report as in Intruder); switching tabs and back "fixed" it.
        One layout pass per body mount is cheap and removes that first frame.

        Refreshing a body whose region is still 0×0 is a no-op, so the pass is
        deferred to the layout frame that gives it a size (bounded by `attempts`).
        """
        try:
            body = self.query_one(f"#{tab_id}-body")
        except NoMatches:
            return
        region = getattr(body, "region", None)
        if attempts > 0 and region is not None and (region.width <= 0 or region.height <= 0):
            self.call_after_refresh(self._settle_tab_body, tab_id, attempts - 1)
            return
        try:
            body.refresh(layout=True)
            for child in body.query("*"):
                if hasattr(child, "_require_update_dimensions"):
                    child._require_update_dimensions = True
                if hasattr(child, "refresh"):
                    child.refresh(layout=True)
        except Exception:
            logger.debug("proxy: sub-tab body layout settle failed for %s", tab_id, exc_info=True)

    def _refresh_tab_data(self, tab_id: str) -> None:
        if tab_id == "tab-http-history":
            self.run_worker(self._reload_table(self._http.filters))
        elif tab_id == "tab-ws-history":
            self.run_worker(self._reload_ws_table())
        else:
            self._sync_intercept_tab_widgets()

    def _sync_intercept_tab_widgets(self) -> None:
        """Intercept tab rebuilt: restore hint/buttons from the queue state."""
        try:
            from textual.widgets import Label

            queued = len(self._intercept_pending)
            hint = "(enable Intercept to capture requests)"
            if self._intercept_req is not None:
                hint = f"▮▮ Intercepted: {self._intercept_req.method} {self._intercept_req.url}"
                if queued:
                    hint += f"  (+{queued} queued)"
            self.query_one("#intercept-hint", Label).update(hint)
        except NoMatches as exc:
            logger.debug("proxy: intercept hint not restored: %s", exc)
        # The body mounted after the request arrived (or after a Special toggle):
        # paint the waiting request so the editor and the hint agree. A synced
        # editor (the user may be typing an edit) is never overwritten.
        if self._intercept_req is not None and not self._intercept_editor_synced:
            self._paint_intercept_editor()

    @on(TabbedContent.TabActivated, "#proxy-subtabs")
    def _on_subtab_activated_lazy(self, event: TabbedContent.TabActivated) -> None:
        """Build the newly selected sub-tab, drop the one left behind."""
        tab_id = getattr(event.tab, "id", "") or ""
        tab_id = tab_id.removeprefix("--content-tab-")
        if not tab_id:
            return
        self.run_worker(self._switch_tab_body(tab_id), group="proxy-tabs", exclusive=True)

    def on_show(self) -> None:
        """The screen is revealed: re-settle the visible sub-tab's body.

        A body can be mounted while the screen is still hidden (Textual lays such a
        subtree out at a zero size), and then the first open paints only its top
        part — the report from Intruder, same mechanism. One layout pass fixes it.
        """
        active = self._active_subtab()
        if active:
            self.call_after_refresh(self._settle_tab_body, active)

    async def _switch_tab_body(self, tab_id: str) -> None:
        """Keep one spare sub-tab mounted (the one just left), unmount the rest."""
        for other in self._TAB_BUILDERS:
            if other in (tab_id, self._previous_tab):
                continue
            await self._unmount_tab_body(other)
        await self._populate_tab(tab_id)
        self._previous_tab = tab_id

    async def _unmount_tab_body(self, tab_id: str) -> None:
        try:
            pane = self.query_one(f"#{tab_id}", TabPane)
        except NoMatches:
            return
        if not pane.children:
            return
        try:
            await pane.remove_children()
        except Exception:
            logger.debug("proxy: sub-tab %s body not unmounted", tab_id, exc_info=True)
            return
        if tab_id == "tab-intercept":
            # The editor widget is gone; a rebuilt body starts with the placeholder,
            # so the waiting request must be painted again by the mount hook.
            self._intercept_editor_synced = False

    # ── Module header (see pentool/tui/header.py) ─────────────────────────
    def _subtab_ids(self) -> tuple[tuple[str, str], ...]:
        return (
            ("tab-intercept", "Intercept"),
            ("tab-http-history", "HTTP History"),
            ("tab-ws-history", "WS History"),
        )

    def _active_subtab(self) -> str:
        try:
            tabs = self.query_one("#proxy-subtabs", TabbedContent)
        except NoMatches:
            return "tab-http-history"
        return tabs.active or "tab-http-history"

    def header_spec(self) -> HeaderSpec:
        """Two-row header: state on row 1, sub-tab actions + chips on row 2."""
        proxy = self._get_proxy()
        running = bool(proxy and getattr(proxy, "is_running", False))
        port = getattr(proxy, "port", 8080)
        intercepting = bool(proxy and getattr(proxy, "intercept_enabled", False))
        skipping = bool(proxy and getattr(proxy, "enforce_scope", False))
        active = self._active_subtab()

        if self._proxy_transition == "starting":
            proxy_label = "⏳ Proxy…"
        elif self._proxy_transition == "stopping":
            proxy_label = "⏳ Proxy…"
        elif running:
            proxy_label = f"● Proxy:{port}"
        else:
            proxy_label = "○ Proxy"

        actions: list[HeaderAction] = []
        if active == "tab-intercept":
            # Forward/Drop stay clickable with nothing intercepted: a disabled
            # button draws the "not allowed" cursor, which users read as a bug
            # rather than as "nothing to act on yet". The handler explains it.
            actions.append(HeaderAction("forward", "⏩ Forward"))
            actions.append(HeaderAction("drop", "✖ Drop"))
            actions.append(HeaderAction("special", "⏎ Special"))

        pending = len(self._intercept_pending) + (1 if self._intercept_req is not None else 0)
        counters: tuple[str, ...] = (f"▮▮ {pending}",) if intercepting and pending else ()

        return HeaderSpec(
            state=(
                HeaderAction("proxy", proxy_label, enabled=running),
                HeaderAction("intercept", "● Intercept" if intercepting else "○ Intercept", enabled=intercepting),
            ),
            counters=counters,
            tabs=tuple(HeaderTab(tab_id, label) for tab_id, label in self._subtab_ids()),
            active_tab=active,
            actions=tuple(actions),
            more=(
                HeaderAction("skip", "☑ Skip out-of-scope: ON" if skipping else "☐ Skip out-of-scope: OFF"),
                HeaderAction("mr", "Match & Replace…"),
                HeaderAction("clear", "Clear history"),
            ),
        )

    def _special_chars_label(self) -> str:
        """Label for the Special-chars toggle (the flag lives on the screen)."""
        return "⏎ Special: ON" if self._intercept_show_special_chars else "⏎ Special: OFF"

    #: Header buttons (see `header_spec`) → methods that run them.
    ACTIONS = {
        "proxy": "action_toggle_proxy",
        "intercept": "action_toggle_intercept",
        "skip": "action_toggle_enforce_scope",
        "forward": "_header_forward",
        "drop": "_header_drop",
        "special": "_header_toggle_special_chars",
        "mr": "action_open_mr",
        "clear": "action_clear_list",
    }

    def _warn_nothing_intercepted(self) -> None:
        """Forward/Drop have no subject until Intercept captured something."""
        self.notify(
            "Nothing intercepted yet — enable Intercept to capture requests",
            severity="warning",
            timeout=3,
        )

    def _header_forward(self) -> None:
        if self._nothing_intercepted():
            self._warn_nothing_intercepted()
            return
        self.action_forward()

    def _header_drop(self) -> None:
        if self._nothing_intercepted():
            self._warn_nothing_intercepted()
            return
        self.action_drop()

    def _header_toggle_special_chars(self) -> None:
        self._toggle_intercept_special_chars(None)

    def _nothing_intercepted(self) -> bool:
        """True when the intercept queue is empty (Forward/Drop have no subject)."""
        return not self._intercept_pending and self._intercept_req is None

    def header_tab_selected(self, tab_id: str) -> None:
        """A sub-tab chip was clicked in the header."""
        try:
            self.query_one("#proxy-subtabs", TabbedContent).active = tab_id
        except NoMatches as exc:
            logger.debug("proxy: header tab %s not applied: %s", tab_id, exc)
            return
        self.refresh_header()

    @on(TabbedContent.TabActivated)
    def _on_subtab_activated(self, _: TabbedContent.TabActivated) -> None:
        """Sub-tab changed (chip, hotkey or intercept auto-switch).

        Row 2 shows the actions of the *active* sub-tab — Forward/Drop only exist
        for Intercept — so the header follows the tabs, whatever changed them.
        """
        self.refresh_header()

    def on_mount(self) -> None:
        self._sync_proxy_button()
        self._sync_intercept_button()
        self._sync_enforce_scope_button()
        self._setup_tooltips()
        # init_storage is called from app.on_mount after _proxy_service injection
        # BUG-C: periodic cleanup of stale _pending_req_ids entries (memory leak fix)
        self.set_interval(300, self._cleanup_pending_req_ids)
        # Load the per-project Scope host list (falls back to the global
        # Config.scope only if this project's DB has nothing saved yet —
        # see _load_scope_setting). Replaces the old "set initial
        # ScopeToggle state from Config" block, which read Config.scope
        # directly and never re-synced proxy.scope itself — the bug behind
        # "★ Scope button stops working after reopening an older project".
        self.run_worker(self._load_scope_setting())
        # Load the per-project "Skip out-of-scope" flag (defaults to OFF for
        # a fresh mount — _reload_from_storage reloads it again after any
        # subsequent project switch)
        self.run_worker(self._load_enforce_scope_setting())
        # Subscribe to WS frames
        try:
            from pentool.core.event_bus import get_event_bus
            from pentool.core.events import WebSocketFrameEvent

            get_event_bus().subscribe(WebSocketFrameEvent, self._on_ws_frame_event)
        except Exception:
            # Without the subscription the WS History tab stays empty forever: no
            # error, no "no frames" message — just empty. The reason (bus import,
            # subscription-key conflict) is visible only in the traceback.
            logger.exception("proxy: WS frame subscription failed")

    def _on_ws_frame_event(self, event) -> None:
        """WS frame received — append to log (thread-safe)."""
        self.app.call_from_thread(self._append_ws_frame, event)

    def _append_ws_frame(self, event) -> None:
        try:
            log = self.query_one("#ws-msg-panel", ContentPanel).content_widget
            opcode = getattr(event, "opcode", 0x1)
            direction = getattr(event, "direction", "")
            payload_text = getattr(event, "payload_text", "")
            payload = getattr(event, "payload", b"")

            _opcode_names = {0x1: "TEXT", 0x2: "BIN", 0x8: "CLOSE", 0x9: "PING", 0xA: "PONG"}
            op_name = _opcode_names.get(opcode, f"0x{opcode:X}")

            if direction.startswith("client"):
                dir_color = "cyan"
                dir_arrow = "→"
            else:
                dir_color = "green"
                dir_arrow = "←"

            if opcode == 0x1:
                body = payload_text[:200] + ("…" if len(payload_text) > 200 else "")
                log.write(
                    f"[{dir_color}]{dir_arrow} {op_name}[/{dir_color}] "
                    f"[dim]{getattr(event, 'request_id', '')}[/dim] "
                    f"{esc(body)}"
                )
            elif opcode == 0x2:
                log.write(
                    f"[{dir_color}]{dir_arrow} {op_name}[/{dir_color}] "
                    f"[dim]{getattr(event, 'request_id', '')}[/dim] "
                    f"[dim]{len(payload)} bytes[/dim]"
                )
            else:
                log.write(
                    f"[{dir_color}]{dir_arrow} {op_name}[/{dir_color}] [dim]{getattr(event, 'request_id', '')}[/dim]"
                )
        except Exception as exc:
            # Frame not rendered. Without this record it is indistinguishable from "no frames arrived".
            logger.debug("proxy: WS frame not rendered: %s", exc)

    def on_unmount(self) -> None:
        """Unsubscribe from EventBus when the widget is removed."""
        try:
            from pentool.core.event_bus import get_event_bus
            from pentool.core.events import WebSocketFrameEvent

            get_event_bus().unsubscribe(WebSocketFrameEvent, self._on_ws_frame_event)
        except Exception:
            # Unsubscribe failed — the bus keeps calling the method of an unmounted
            # screen; that is exactly the leak ADR-6 fixes. A traceback is needed:
            # a single line does not show whether the bus missed the subscription or
            # failed inside it.
            logger.exception("proxy: WS frame unsubscribe failed on unmount")

    async def _table_or_wait(self, selector: str, timeout: float = 2.0) -> DataTable | None:
        """Return the table, waiting for it to mount (lazy sub-tabs mount a frame later)."""
        return await history_pipeline.table_or_wait(self, selector, timeout=timeout)

    #: Differences between the two history tables (see `history_pipeline.py`).
    _HISTORY_VIEWS: dict[str, dict[str, object]] = history_pipeline.HISTORY_VIEWS

    def _history_tab(self, kind: str) -> HistoryTab:
        """The state object of one history table (see `history_tab.py`)."""
        return history_pipeline.history_tab(self, kind)

    # ── HistoryTab host: the object reaches the widget tree only through these ────

    def history_service(self):
        """The proxy storage service, or None while it is not open yet."""
        return history_pipeline.history_service(self)

    async def history_table(self, selector: str, timeout: float = 2.0):
        """The mounted table, waiting up to *timeout*; None when it never appears."""
        return await history_pipeline.history_table(self, selector, timeout=timeout)

    def history_table_now(self, selector: str):
        """The mounted table right now, or None — never waits, never raises."""
        return history_pipeline.history_table_now(self, selector)

    def history_batch(self):
        """Context manager for one layout pass over several widget updates."""
        return history_pipeline.history_batch(self)

    # ── pipelines: thin delegations, the work is in HistoryTab / history_pipeline ──

    async def _reload_history(
        self,
        kind: str,
        filters: FilterSpec | None = None,
        order_by: str | None = None,
        order_dir: str = "desc",
    ) -> None:
        """Load/reload the newest page of one history table from storage."""
        await history_pipeline.reload_history(self, kind, filters, order_by, order_dir)

    async def _reload_table(
        self,
        filters: FilterSpec | None = None,
        order_by: str | None = None,
        order_dir: str = "desc",
    ) -> None:
        """HTTP History: the shared pipeline with the HTTP view configuration."""
        await history_pipeline.reload_table(self, filters, order_by, order_dir)

    async def _reload_ws_table(
        self,
        filters: FilterSpec | None = None,
        order_by: str | None = None,
        order_dir: str = "desc",
    ) -> None:
        """WS History: the shared pipeline with the WS view configuration."""
        await history_pipeline.reload_ws_table(self, filters, order_by, order_dir)

    async def _load_more_history(self, kind: str = "http") -> None:
        """Load one older page of one history table (see `HistoryTab.load_older`)."""
        await history_pipeline.load_more_history(self, kind)

    async def _load_more_ws_history(self) -> None:
        """WS History: the shared older-page pipeline with the WS view configuration."""
        await history_pipeline.load_more_ws_history(self)

    def _update_history_count_label(self) -> None:
        """HTTP History counter ("Showing N of M")."""
        history_pipeline.update_history_count_label(self)

    def _update_ws_history_count_label(self) -> None:
        """WS History counter — the same rule and the same text cache as HTTP."""
        history_pipeline.update_ws_history_count_label(self)

    def _invalidate_history_arrow(self, kind: str) -> None:
        """Forget the Arrow snapshot of *kind* — the table moved on without it."""
        history_pipeline.invalidate_history_arrow(self, kind)

    def on_proxy_data_table_scrolled_to_top(self, event: ProxyDataTable.ScrolledToTop) -> None:
        """Load one older page when a history table hits the top (infinite scroll)."""
        history_pipeline.on_proxy_data_table_scrolled_to_top(self, event)

    def _setup_tooltips(self) -> None:
        # The module toolbar moved to the header (see header_spec): those buttons
        # carry their tooltips from the spec now, so only the panel-local button
        # is left here.
        tooltips = {
            "btn-ca-cert": "Install CA certificate",
        }
        for btn_id, tip in tooltips.items():
            try:
                self.query_one(f"#{btn_id}", ToolbarButton).tooltip = tip
            except NoMatches as exc:
                # The button is not in the tree — it needs no tooltip; but it is
                # exactly this silence that hides a typo in the id.
                logger.debug("proxy: tooltip for #%s not set: %s", btn_id, exc)

    def load_from_project(self) -> None:
        """Called after a project switch — reloads the table from the (already switched) storage."""
        history_pipeline.load_from_project(self)

    async def _reload_from_proxy(self) -> None:
        """Sync storage from the in-memory proxy (for history clear/reset)."""
        await history_pipeline.reload_from_proxy(self)

    async def reload_from_project(self, db_path: str) -> None:
        """Read the project that is now open (contract: ProjectReloadable)."""
        await history_pipeline.reload_project(self, db_path)

    async def clear_view(self) -> None:
        """Empty the table and the detail panels — the project behind them changed."""
        await history_pipeline.clear_view(self)

    async def reset_for_new_project(self) -> None:
        """A brand-new project starts with an empty scope, not the old one."""
        await history_pipeline.reset_for_new_project(self)

    async def _reload_from_storage(self, is_new: bool = False) -> None:
        """Reload the table from current storage without clearing data."""
        await history_pipeline.reload_from_storage(self, is_new=is_new)

    def add_request_row(self, req: object) -> None:
        """Called from app when a new request arrives (before a response)."""
        if not isinstance(req, InterceptedRequest):
            return
        if req.id in self._pending_req_ids:
            logger.debug("PROXY SCREEN: add_request_row: duplicate req.id=%s, skipping", req.id)
            return
        # Hot path: one line per captured request. `DEBUG` on purpose — INFO here
        # means the journal grows linearly with traffic (T-026/T-021: 4.7 GB in a
        # week), and a write plus a flush per packet is I/O on every capture.
        logger.debug(
            "PROXY SCREEN: add_request_row: %s %s (id=%s, ws=%s)",
            req.method,
            req.url,
            req.id,
            req.is_websocket,
        )
        self._pending_req_ids[req.id] = -1
        self._pending_req_ids_ts[req.id] = time.time()
        self.run_worker(self._store_request(req))

    def _cleanup_pending_req_ids(self) -> None:
        """Periodic cleanup of stale _pending_req_ids (requests never completed)."""
        history_pipeline.cleanup_pending_req_ids(self)

    def update_request_row(self, req: object) -> None:
        """Called from app when a request is fully complete (with response)."""
        if not isinstance(req, InterceptedRequest):
            return
        status = req.get_response().status if req.get_response() else None
        # One line per completed request — same rule as add_request_row above.
        logger.debug(
            "PROXY SCREEN: update_request_row: %s %s → %s (id=%s)",
            req.method,
            req.url,
            status,
            req.id,
        )
        self.run_worker(self._update_and_reload(req))

    async def _store_request(self, req: InterceptedRequest) -> None:
        if self._proxy_service is None:
            return
        row_id = await self._proxy_service.store_request(req)
        if row_id is not None:
            if req.id in self._dropped_req_ids:
                self._dropped_req_ids.discard(req.id)
                self._pending_req_ids.pop(req.id, None)
                self._pending_req_ids_ts.pop(req.id, None)
                await self._proxy_service.delete_request(row_id)
                return
            # Per-request line: DEBUG, otherwise the journal grows with traffic.
            logger.debug("PROXY SCREEN: _store_request: saved req.id=%s as row_id=%d", req.id, row_id)
            self._pending_req_ids[req.id] = row_id

    async def _wait_for_row_id(self, req: InterceptedRequest) -> int | None:
        """Wait until _store_request replaces the -1 sentinel with a real row_id."""
        return await history_pipeline.wait_for_row_id(self, req)

    async def _update_and_reload(self, req: InterceptedRequest) -> None:
        await history_pipeline.update_and_reload(self, req)

    def _schedule_filter_reload(self) -> None:
        """Coalesce full filtered reloads while live traffic is streaming in."""
        history_pipeline.schedule_filter_reload(self)

    async def _flush_filter_reload(self) -> None:
        """Fire one coalesced filtered reload (debounce window has closed)."""
        await history_pipeline.flush_filter_reload(self)

    def _append_row_to_table(self, req: InterceptedRequest, row_id: int) -> None:
        """Incrementally add a single row — debounced at 150 ms."""
        history_pipeline.append_row_to_table(self, req, row_id)

    def _flush_pending_rows(self) -> None:
        """Append queued HTTP rows incrementally (see `HistoryTab.flush`)."""
        history_pipeline.flush_pending_rows(self)

    def _append_ws_row_to_table(self, req: InterceptedRequest, row_id: int) -> None:
        """Incrementally add a single WS row — debounced like HTTP."""
        history_pipeline.append_ws_row_to_table(self, req, row_id)

    def _flush_pending_ws_rows(self) -> None:
        """Append queued WS rows incrementally (see `HistoryTab.flush`)."""
        history_pipeline.flush_pending_ws_rows(self)

    def _select_row(self, row_idx: int) -> None:
        """Highlight of an HTTP History row → details, debounced by 0.25 s."""
        history_pipeline.select_row(self, row_idx)

    def _select_ws_row(self, row_idx: int) -> None:
        """Highlight of a WS History row → details, loaded at once (WS rows are few)."""
        history_pipeline.select_ws_row(self, row_idx)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        history_pipeline.on_data_table_row_selected(self, event)

    def on_proxy_data_table_comment_icon_clicked(self, event: "ProxyDataTable.CommentIconClicked") -> None:
        """Single left-click landing in the Host column opens the comment dialog when present."""
        history_pipeline.on_comment_icon_clicked(self, event)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        """Row highlighted → load details with debounce."""
        history_pipeline.on_data_table_row_highlighted(self, event)

    def on_data_table_cell_highlighted(self, event: DataTable.CellHighlighted) -> None:
        """Give focus to DataTable on any cursor movement — required for mouse scroll."""
        history_pipeline.on_data_table_cell_highlighted(self, event)

    def _debounced_load(self, row_id: int | None) -> None:
        """Run _load_row_details with guard against widget-removed race."""
        history_pipeline.debounced_load(self, row_id)

    async def _load_row_details(self, row_id: int | None) -> None:
        await history_pipeline.load_row_details(self, row_id)

    async def _load_ws_row_details(self, row_id: int) -> None:
        await history_pipeline.load_ws_row_details(self, row_id)

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        """Sort one history table by clicking its header."""
        history_pipeline.on_data_table_header_selected(self, event)

    def on_proxy_filter_bar_filter_changed(self, event: FilterBar.FilterChanged) -> None:
        """HTTP History filter changed → reload."""
        history_pipeline.on_http_filter_changed(self, event)

    def on_ws_filter_bar_filter_changed(self, event: WsFilterBar.FilterChanged) -> None:
        """WS History filter changed → reload."""
        history_pipeline.on_ws_filter_changed(self, event)

    def action_toggle_inspector(self) -> None:
        self._inspector_visible = not self._inspector_visible
        try:
            panel = self.query_one("#inspector-panel", InspectorPanel)
            if self._inspector_visible:
                panel.add_class("-visible")
            else:
                panel.remove_class("-visible")
        except NoMatches as exc:
            # The flag is already toggled but the panel is not: the next click flips
            # the flag back and panel and state diverge for good. `NoMatches` — the
            # panel is not in the tree (the tab is not mounted).
            logger.debug("proxy: inspector panel not toggled: %s", exc)

    def _switch_proxy_tab(self, tab_id: str) -> None:
        """Switch to a Proxy tab and focus the table."""
        try:
            from textual.widgets import TabbedContent

            tabs = self.query_one(TabbedContent)
            tabs.active = tab_id
            # Focus the DataTable in the target tab
            self.call_after_refresh(self._focus_tab_table, tab_id)
            # Reload the table if switching to HTTP History — rows may have
            # accumulated in _rows_cache while the table was off-screen and
            # query_one("#request-list") was failing (TabPane hidden = widget
            # not in DOM). Without this, cached rows never appear.
            if tab_id == "tab-http-history":
                self.call_after_refresh(self._reload_http_history_on_switch)
        except Exception as exc:
            # The tab hotkey was pressed but the tab did not switch — exactly what
            # the user describes as "the key does not work".
            logger.debug("proxy: switch to tab %s failed: %s", tab_id, exc)

    def _reload_http_history_on_switch(self) -> None:
        """Rebuild the backend from the row cache when switching to HTTP History."""
        try:
            table = self.query_one("#request-list", DataTable)
            if not self._http.rows:
                return
            arrow = _rows_to_arrow(self._http.rows)
            table.set_data(arrow)  # set_data already resets caches and dimensions
            self._http.arrow = arrow  # the table and the snapshot agree again
            table.scroll_end(animate=False)
        except Exception:
            # The table keeps its old contents even though rows are in the cache —
            # exactly the case this method was written to fix.
            logger.error("proxy: HTTP history not rebuilt on tab switch", exc_info=True)

    def _focus_tab_table(self, tab_id: str) -> None:
        try:
            from textual.widgets import DataTable
            from textual_fastdatatable import DataTable as FastDT

            pane = self.query_one(f"#{tab_id}")
            for cls in (FastDT, DataTable):
                try:
                    table = pane.query_one(cls)
                    table.focus()
                    return
                except Exception as exc:
                    # Normal case: the Intercept tab has no table at all. The log
                    # entry is there to tell this apart from a typo in the class.
                    logger.debug("proxy: no %s in #%s: %s", cls.__name__, tab_id, exc)
        except Exception as exc:
            # No such tab — focus stays where it was.
            logger.debug("proxy: pane #%s not found for focusing: %s", tab_id, exc)

    def action_focus_tab_history(self) -> None:
        """Switch to HTTP History."""
        self._switch_proxy_tab("tab-http-history")

    def action_focus_tab_intercept(self) -> None:
        """Switch to Intercept."""
        self._switch_proxy_tab("tab-intercept")

    def action_focus_tab_ws(self) -> None:
        """Switch to WS History."""
        self._switch_proxy_tab("tab-ws-history")

    def _show_context_menu_at_cursor(self) -> None:
        history_actions.show_context_menu_at_cursor(self)

    def action_send_to_repeater(self) -> None:
        history_actions.action_send_to_repeater(self)

    def action_copy_url(self) -> None:
        """Copy selected request URL to clipboard."""
        history_actions.action_copy_url(self)

    def action_open_in_browser(self) -> None:
        """Open selected URL in Lightpanda viewer."""
        history_actions.action_open_in_browser(self)

    def action_context_menu(self) -> None:
        """Show context menu for selected row."""
        history_actions.action_context_menu(self)

    def action_send_to_scanner(self) -> None:
        """Send selected request to Scanner."""
        history_actions.action_send_to_scanner(self)

    def action_hide_detail(self) -> None:
        """Hide/close the request inspector detail panel."""
        history_actions.action_hide_detail(self)

    def _send_to_intruder(self) -> None:
        history_actions.send_to_intruder(self)

    async def _do_send_to(self, target: str) -> None:
        await history_actions.do_send_to(self, target)

    def _auto_add_host_to_target(self, url: str) -> None:
        """Automatically add the host from a URL to the Target sitemap."""
        history_actions.auto_add_host_to_target(self, url)

    def _open_in_lightpanda(self) -> None:
        """Open selected URL in Lightpanda viewer modal."""
        history_actions.open_in_lightpanda(self)

    async def _do_lightpanda(self) -> None:
        await history_actions.do_lightpanda(self)

    def _copy_selected_url(self) -> None:
        history_actions.copy_selected_url(self)

    async def _do_copy_url(self) -> None:
        await history_actions.do_copy_url(self)

    async def _get_selected_parsed(self):
        return await history_actions.get_selected_parsed(self)

    def _copy_as(self, action: str) -> None:
        history_actions.copy_as(self, action)

    async def _do_copy_as(self, action: str) -> None:
        await history_actions.do_copy_as(self, action)

    def _open_in_browser(self) -> None:
        history_actions.open_in_browser(self)

    async def _do_open_in_browser(self) -> None:
        await history_actions.do_open_in_browser(self)

    def _save_request_txt(self) -> None:
        history_actions.save_request_txt(self)

    async def _do_save_request_txt(self) -> None:
        await history_actions.do_save_request_txt(self)

    def _delete_selected_request(self) -> None:
        history_actions.delete_selected_request(self)

    async def _do_delete_selected(self) -> None:
        await history_actions.do_delete_selected(self)

    #: Detail panes per history kind (see `history_pipeline.py`).
    _DETAIL_PANES: dict[str, tuple[str, str, str | None]] = history_pipeline.DETAIL_PANES

    def _selected_entry_id(self, kind: str) -> int | None:
        """The highlighted row id of that tab — the race guard is keyed per table."""
        return history_pipeline.selected_entry_id(self, kind)

    def _render_entry_details(self, entry: dict, kind: str = "http") -> None:
        """Paint one history entry into the detail panes of its own tab."""
        history_pipeline.render_entry_details(self, entry, kind)

    def action_load_history(self) -> None:
        self.run_worker(self._reload_table(self._http.filters))

    def action_toggle_proxy(self) -> None:
        proxy = self._get_proxy()
        # Instant feedback in the header — before the thread actually starts or
        # stops. The label lives in the header spec now, so the state is a field
        # on the screen and `refresh_header()` repaints it.
        if proxy and not proxy.is_running:
            self._proxy_transition = "starting"
        elif proxy and proxy.is_running:
            self._proxy_transition = "stopping"
        self.refresh_header()
        self.app.action_toggle_proxy()  # type: ignore[attr-defined]
        self.call_after_refresh(self._sync_proxy_button)

    def action_clear_list(self) -> None:
        proxy = self._get_proxy()
        if proxy:
            proxy.clear_requests()
        self.run_worker(self._do_clear_table())
        try:
            self.query_one("#req-editor", HttpView).clear()
            self.query_one("#resp-viewer", HttpView).clear()
        except NoMatches as exc:
            # History cleared but the panels still show a request that no longer exists.
            logger.debug("proxy: detail panels not cleared with history: %s", exc)
        self._selected_req_id = None
        self._selected_ws_req_id = None

    async def _do_clear_table(self) -> None:
        if self._proxy_service is not None and self._proxy_service.is_storage_ready():
            await self._proxy_service.clear_history()
        # Also drop retained ProxyRequestCaptured/Completed metadata from the
        # EventBus ring buffer — otherwise "Clear" empties the visible table
        # but old request records linger in bus._history until they age out
        # naturally (up to max_history=10_000 entries later).
        try:
            from pentool.core.event_bus import get_event_bus
            from pentool.core.events import ProxyRequestCaptured, ProxyRequestCompleted

            get_event_bus().clear_history((ProxyRequestCaptured, ProxyRequestCompleted))
        except Exception as exc:
            logger.debug("PROXY SCREEN: _do_clear_table: EventBus history purge failed: %s", exc)
        self._http.clear()
        try:
            table = self.query_one("#request-list", DataTable)
            table.clear_data()
            table.refresh()
        except Exception as exc:
            # Cache and counter are zeroed but the table is not: it will show rows
            # that no longer exist, with no way to notice it.
            logger.debug("proxy: table not cleared with history: %s", exc)
        self._update_history_count_label()

    def action_toggle_enforce_scope(self) -> None:
        """Toggle the 'Skip out-of-scope' capture filter (per-project, persisted to DB)."""
        proxy = self._get_proxy()
        if proxy is None:
            return
        enabled = not proxy.enforce_scope
        proxy.set_enforce_scope(enabled)
        # Pass `enabled` explicitly instead of letting _sync_enforce_scope_button
        # re-read proxy.enforce_scope — set_enforce_scope() defers the actual
        # attribute write via call_soon_threadsafe onto the proxy's own event
        # loop (a different thread) when the proxy is running, so reading it
        # back immediately here could still see the OLD value. That's what
        # made the button's checkbox lag one click behind the real state:
        # click 1 flips the real flag (eventually) but the button re-read the
        # stale value and showed unchecked; click 2 then showed the PREVIOUS
        # click's real state while flipping the flag again for next time.
        self._sync_enforce_scope_button(enabled)
        self.run_worker(self._save_enforce_scope_setting(enabled))
        if enabled and not proxy.scope:
            # Scope host list is empty — is_in_scope() treats an empty list as
            # "everything matches", so there is nothing to tunnel yet. Without
            # this, turning the toggle on looks like it silently does nothing.
            self.notify_user(
                "Skip out-of-scope: ON, but Scope has no hosts yet — "
                "everything still counts as in-scope. Add hosts via the "
                "'Scope' button to actually filter traffic.",
                severity="warning",
                timeout=5,
            )
        else:
            self.notify_user(
                (
                    "Skip out-of-scope: ON — non-scope traffic will be tunneled, not captured"
                    if enabled
                    else "Skip out-of-scope: OFF — all traffic is captured regardless of Scope"
                ),
                timeout=3,
            )

    async def _save_enforce_scope_setting(self, enabled: bool) -> None:
        """Save enforce-scope flag per-project (DB)."""
        try:
            from pentool.services.project_settings import set_setting

            db_path = self._get_db_path()
            if db_path:
                await set_setting(db_path, "proxy.enforce_scope", "1" if enabled else "0")
        except Exception:
            logger.warning("_save_enforce_scope_setting: setting not saved", exc_info=True)

    async def save_scope_setting(self, hosts: list[str]) -> None:
        """Persist the scope of this project (public: the app calls it)."""
        await self._save_scope_setting(hosts)

    async def _save_scope_setting(self, hosts: list[str]) -> None:
        """Save scope host list per-project."""
        try:
            from pentool.services.project_settings import set_setting

            db_path = self._get_db_path()
            if db_path:
                await set_setting(db_path, "proxy.scope", json.dumps(hosts))
        except Exception:
            logger.warning("_save_scope_setting: scope not saved", exc_info=True)

    async def _load_scope_setting(self, is_new: bool = False) -> None:
        """Load persisted scope for the current project."""
        proxy = self._get_proxy()
        if proxy is None:
            return
        hosts: list[str] | None = None
        try:
            from pentool.services.project_settings import get_setting

            db_path = self._get_db_path()
            raw = await get_setting(db_path, "proxy.scope", None) if db_path else None
            if raw is not None:
                hosts = json.loads(raw)
        except Exception:
            logger.warning("_load_scope_setting: scope not read", exc_info=True)
            hosts = None
        if hosts is None and not is_new:
            try:
                from pentool.core.config import get_config

                hosts = list(get_config().scope)
            except Exception:  # logging-ok: a new project has no scope setting — this is expected
                # The project has no scope setting yet and the global config is
                # unavailable — then the scope really is empty. The log entry tells
                # this apart from a failure.
                logger.debug("proxy: global scope not available")
                hosts = []
        if hosts is None:
            hosts = []
        logger.info("PROXY: load_scope_setting -> %d host(s)", len(hosts))
        proxy.set_scope(hosts)
        try:
            from pentool.tui.widgets.proxy_filter_bar import ProxyFilterBar
            from pentool.tui.widgets.toolbar_button import ToolbarButton

            filter_bar = self.query_one("#filter-bar", ProxyFilterBar)
            st = filter_bar.query_one("#fb-scope", ToolbarButton)
            if hosts:
                st.remove_class("disabled")
            else:
                st.add_class("disabled")
        except Exception:
            # The Scope button will show the wrong state (disabled while scope is
            # populated) — the most annoying of the small symptoms.
            logger.warning("proxy: scope toggle not synced", exc_info=True)

    async def _load_enforce_scope_setting(self) -> None:
        """Load persisted 'skip out-of-scope' flag for the current project."""
        proxy = self._get_proxy()
        if proxy is None:
            return
        enabled: bool = False
        try:
            from pentool.services.project_settings import get_setting

            db_path = self._get_db_path()
            raw = await get_setting(db_path, "proxy.enforce_scope", None) if db_path else None
            if raw is not None:
                enabled = json.loads(raw)
        except Exception:
            # The flag stays OFF. That is the safe outcome (no filtering), but it is
            # exactly why a read failure is easily mistaken for "no setting saved".
            logger.warning("proxy: enforce_scope setting not read", exc_info=True)
        logger.info("PROXY: load_enforce_scope_setting -> enforce=%s", enabled)
        proxy.set_enforce_scope(enabled)
        if enabled:
            self._sync_enforce_scope_button(True)

    def _sync_enforce_scope_button(self, enabled: bool | None = None) -> None:
        """Repaint the Skip-out-of-scope state in the header.

        Kept as a method (and named like before) because several call sites —
        project switch, settings load, toolbar action — still call it; the state
        itself is read from the proxy inside `header_spec()`.
        """
        self.refresh_header()

    def action_open_mr(self) -> None:
        proxy = self._get_proxy()
        rules = proxy.match_replace_rules if proxy else []
        from pentool.tui.dialogs.match_replace_dialog import MatchReplaceDialog

        def _apply(result: list[MatchReplaceRule] | None) -> None:
            if result is not None and proxy is not None:
                proxy.match_replace_rules = result

        self.app.push_screen(MatchReplaceDialog(rules), _apply)

    def action_open_ca_cert(self) -> None:
        from pentool.core.config import get_config
        from pentool.tui.dialogs.cert_dialog import CertInstallDialog

        ca_path = str(get_config().cert_dir) + "/ca.crt"
        self.app.push_screen(CertInstallDialog(ca_path))

    def _sync_proxy_button(self) -> None:
        """Repaint the proxy state in the header (label + counter come from the spec)."""
        self._proxy_transition = ""
        self.refresh_header()

    def update_proxy_label(self, running: bool, port: int) -> None:
        self._sync_proxy_button()

    def update_intercept_label(self, enabled: bool) -> None:
        self._sync_intercept_button()

    # IDs of containers belonging to text panels (Request/Response)
    _TEXT_PANEL_IDS = history_actions.TEXT_PANEL_IDS

    def _is_in_text_panel(self, widget) -> bool:
        """Check whether the widget or one of its ancestors is a text panel."""
        return history_actions.is_in_text_panel(self, widget)

    def on_proxy_data_table_context_menu_request(self, event: ProxyDataTable.ContextMenuRequest) -> None:
        """Context menu for the HTTP History row under the pointer (Ctrl+click / right-click)."""
        history_actions.on_proxy_data_table_context_menu_request(self, event)

    def on__base_http_widget_context_menu_request(self, event) -> None:
        """Ctrl+click / right-click on any _BaseHttpWidget → context menu."""
        history_actions.on_base_http_widget_context_menu_request(self, event)

    def on_mouse_down(self, event) -> None:
        history_actions.on_mouse_down(self, event)

    def on_click(self, event) -> None:
        history_actions.on_click(self, event)

    def _open_context_menu(self, x: int, y: int) -> None:
        """Context menu for a row in the HTTP History table."""
        history_actions.open_context_menu(self, x, y)

    # ── RequestContextMenuMixin impl ──────────────────────────────────────────

    def _cm_get_raw_request(self) -> str:
        """Raw HTTP of the selected request, whichever history tab is in front."""
        return history_actions.cm_get_raw_request(self)

    def _get_selected_host_sync(self) -> str:
        """Synchronously get the host of the selected request from the cache."""
        return history_actions.get_selected_host_sync(self)

    def _on_ctx_action(self, action: str) -> None:
        history_actions.on_ctx_action(self, action)

    def _scope_action_for_selected(self, add: bool) -> None:
        """Add or remove the selected request's host from scope."""
        history_actions.scope_action_for_selected(self, add)

    async def _do_scope_action(self, add: bool) -> None:
        await history_actions.do_scope_action(self, add)

    def _sync_target_host_scope(self, host: str, in_scope: bool) -> None:
        history_actions.sync_target_host_scope(self, host, in_scope)

    # ── Colors available for marking requests ─────────────────────────────────

    _COLOR_OPTIONS: list[tuple[str, str]] = history_actions.COLOR_OPTIONS

    def _mark_dialog(self) -> None:
        """Show color picker for the selected request."""
        history_actions.mark_dialog(self)

    async def _mark_request(self, request_id: int, color: str) -> None:
        """Set color mark for request — color is written to BOTH `color` and `tags` columns."""
        await history_actions.mark_request(self, request_id, color)

    def _comment_dialog(self, initial_comment: str | None = None) -> None:
        """Show comment edit modal (on-demand, context-menu or click)."""
        history_actions.comment_dialog(self, initial_comment)

    async def _save_comment(self, request_id: int, comment: str) -> None:
        """Save comment to database."""
        await history_actions.save_comment(self, request_id, comment)

    def on_context_menu_item_selected(self, event: ContextMenu.ItemSelected) -> None:
        history_actions.on_context_menu_item_selected(self, event)
