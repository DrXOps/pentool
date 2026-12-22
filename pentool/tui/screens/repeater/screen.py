"""Repeater screen — manual HTTP request sender."""

from __future__ import annotations

import re
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import Static, TabbedContent, TabPane, TextArea
from textual.widgets.text_area import Selection

from pentool.core.logging import get_logger
from pentool.services.repeater_service import RepeaterService
from pentool.tui.header import HeaderAction, HeaderSpec
from pentool.tui.hotkeys.defaults import REPEATER_BINDINGS
from pentool.tui.mixins.autosave import AutoSaveMixin
from pentool.tui.mixins.request_context_menu import RequestContextMenuMixin
from pentool.tui.screens.base import BaseModuleScreen
from pentool.tui.screens.module_screen import ModuleScreen
from pentool.tui.widgets.diff_panel import DiffPanel
from pentool.tui.widgets.request_editor import RequestEditor, ResponseViewer
from pentool.tui.widgets.resizable import ResizableRow
from pentool.tui.widgets.search_bar import SearchBar
from pentool.tui.widgets.tab_panel import TabbedContentPanel
from pentool.tui.widgets.tab_registry import TabRegistry
from pentool.tui.widgets.toolbar_button import ToolbarButton

_CSS = (Path(__file__).parent / "screen.tcss").read_text(encoding="utf-8")

logger = get_logger(__name__)

#: Frames to wait for a freshly mounted editor to compose its TextArea. Mount
#: is asynchronous and `call_after_refresh` runs once per frame; a slow machine
#: (CI) can take more frames than a local run, so the cap is generous — it
#: exists only so a genuinely broken compose fails loudly instead of
#: rescheduling forever.
_MOUNT_ATTEMPTS = 30


class _TabState:
    """State of a single Repeater tab."""

    def __init__(self, tab_id: str, name: str, tab_uid: str = "") -> None:
        self.tab_id = tab_id
        self.name = name
        import uuid as _uuid

        # Stable tab identity: survives a rename and a restart. For a restored
        # tab the uid comes from the DB instead of being generated anew — else
        # every reload would create new rows while the old ones stayed behind as
        # orphans.
        self.tab_uid: str = tab_uid or _uuid.uuid4().hex
        self.request_text: str = "GET / HTTP/1.1\r\nHost: example.com\r\n\r\n"
        self.response_text: str = ""
        # Response snapshot of the *previous* send: the Ctrl+D diff compares it with
        # the current answer (the request side has `last_sent_text`).
        self.last_response_text: str = ""
        self.sending: bool = False
        # Snapshot of request_text at the moment of the last successful
        # Send. None means "never sent yet" — used both for the "*" dirty
        # marker on the tab label and for the Ctrl+D diff panel.
        self.last_sent_text: str | None = None
        self.is_dirty: bool = False
        #: Last label written to the tab bar — avoids a DOM update per keystroke.
        self.shown_label: str = ""
        # True only once the tab's editor has been created and filled from
        # `request_text`. Until then the editor is empty for a reason — it does
        # not exist yet — and reading it back would overwrite the default
        # request with "". `TabbedContent` announces a fresh tab twice, and the
        # second announcement lands before the editor is filled, so without
        # this flag every new tab opened empty.
        self.ui_ready: bool = False


class RepeaterScreen(AutoSaveMixin, BaseModuleScreen, RequestContextMenuMixin, ModuleScreen):
    """Repeater module screen."""

    DEFAULT_CSS = _CSS

    BINDINGS = REPEATER_BINDINGS

    _sort_col_idx: int | None = None
    _sort_reverse: bool = False
    _HIST_COL_LABELS = ["ID", "Method", "URL", "Status", "Length", "Time"]

    # Tab rename is handled by the tabs panel itself (it ships the input field and
    # applies the name), so the screen deliberately has no rename config and no
    # `_rename_state`: `BaseModuleScreen` answers "not our tab".

    # RequestContextMenuMixin config — Repeater: Send to Intruder + Scanner, no nmap
    _cm_show_nmap = False
    _cm_show_send_intruder = True
    _cm_show_send_scanner = True

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        # Document tabs: states and the active id live in the shared registry, the
        # panes and labels in `TabbedContentPanel` (step 11). The screen keeps neither
        # a tab list nor a tab counter — the panel names the tabs and owns the strip.
        self._tab_registry: TabRegistry[_TabState] = TabRegistry()
        self._tabs_panel: TabbedContentPanel[_TabState] = TabbedContentPanel(
            id="repeater-tabs-panel",
            # The inner TabbedContent keeps its historical id: hotkeys, tests and the
            # `#repeater-tabs` selector keep addressing the same widget.
            content_id="repeater-tabs",
            tab_id_prefix="tab-",
            build_tab_ui=self._build_tab_ui,
            rename_input_id="repeater-rename-input",
            rename_tab=self._on_tab_renamed,
            min_tabs=1,
            registry=self._tab_registry,
        )
        self._tabs_panel.set_default_state_factory(lambda tab_id, name: _TabState(tab_id, name))
        self._sending: bool = False
        self._follow_redirects: bool = True
        self._search_matches: list[int] = []
        self._search_current: int = 0
        self._search_query: str = ""
        self._search_last_query: str = ""
        self._search_regex: bool = False
        self._search_target: str = "request"  # "request" | "response" — syncs with the SearchBar
        self._tab_click_time: float = 0.0
        self._tab_click_id: str | None = None
        # Generation counter to stale-load protection — bumped on every
        # reset_for_new_project()/reload_from_project() so deferred workers
        # from a prior project no-op instead of resurrecting stale tabs.
        self._tabs_generation: int = 0
        self._running_save_tasks: list[str] = []  # worker names for auto-save, cancelled on exit
        # Single persistent RepeaterAPI — created lazily via _get_api()
        self._repeater_api = None
        # The screen is being torn down (app stopped or left the module):
        # deferred call_after_refresh must not create tabs any more.
        self._tearing_down: bool = False
        #: The tab the user was on, persisted with the project (BUG-29): tab rows
        #: are restored, but *which* one was active is not part of them.
        self._active_tab_uid: str = ""
        #: A tab that must become active once the restore finishes (BUG-28):
        #: "Send to Repeater" creates its tab while the DB restore is still in
        #: flight, and the restore used to activate the last restored tab instead.
        self._pending_active_tab: str | None = None
        self._tabs_loaded: bool = False

    # ── Query-one short-hands ──────────────────────────────────────────────
    # All 43 query_one() calls replaced with property/helper accessors below
    # so selector strings live in one place and the logic reads concisely.

    @property
    def _tabs(self) -> list[_TabState]:
        """Tab states in strip order — a read-only view of the registry.

        Kept as a name because half the screen (and its tests) reads the set of
        tabs; the source is the registry, so there is nothing to keep in sync.
        """
        return self._tab_registry.states

    @property
    def _active_tab_id(self) -> str | None:
        """The active tab is owned by the registry; the screen only reads it."""
        return self._tab_registry.active_id

    @property
    def _tabs_w(self) -> TabbedContent:
        """The inner `TabbedContent` (hotkeys and tests address it by its old id)."""
        return self._tabs_panel.tabs_content

    def _search_bar_for(self, side: str) -> SearchBar:
        """The bar mounted inside the request or the response panel of the active tab."""
        tab_id = self._active_tab_id
        if tab_id is None:
            raise NoMatches("no active tab")
        suffix = "req" if side == "request" else "resp"
        return self.query_one(f"#search-bar-{tab_id}-{suffix}", SearchBar)

    @property
    def _search_bar(self) -> SearchBar:
        """The open search bar, or the one for the last target side."""
        for side in ("request", "response"):
            bar = self._search_bar_for(side)
            if bar.display:
                return bar
        return self._search_bar_for(self._search_target)

    def _search_target_for_focus(self) -> str | None:
        """``"request"``/``"response"`` for the panel under the cursor, else None.

        The owner asked for the field to open in the block the cursor is in: the
        search used to follow a global Req/Resp toggle and often searched the other
        panel than the one being read.
        """
        tab_id = self._active_tab_id
        if tab_id is None:
            return None
        try:
            node = self.screen.focused
        except Exception:  # noqa: BLE001 — bare screen in tests
            node = None
        if node is None:
            return None
        try:
            panels = {"request": self._editor(tab_id), "response": self._viewer(tab_id)}
        except Exception:
            return None
        while node is not None:
            for name, panel in panels.items():
                if node is panel:
                    return name
            node = getattr(node, "parent", None)
        return None

    def _focus_search_panel(self) -> None:
        """Give the cursor back to the searched panel (after Esc)."""
        tab_id = self._active_tab_id
        if tab_id is None:
            return
        try:
            panel = self._viewer(tab_id) if self._search_target == "response" else self._editor(tab_id)
            content = getattr(panel, "content_widget", None)
            if content is not None:
                content.focus()
        except Exception:
            logger.debug("repeater: search panel not focused", exc_info=True)

    @property
    def _cancel_btn(self) -> ToolbarButton:
        """Kept for external callers; the button itself is in the module header.

        Send/Cancel moved to the header (`header_spec`), so nothing inside this
        screen should poke them directly — use `refresh_header()`.
        """
        return self.app.query_one("#hdr-state-2", ToolbarButton)

    @property
    def _send_btn(self) -> ToolbarButton:
        """See `_cancel_btn`: Send is a header state button now."""
        return self.app.query_one("#hdr-state-1", ToolbarButton)

    @property
    def _status_bar(self) -> Static:
        return self.query_one("#status-bar", Static)

    @property
    def _diff_panel(self) -> DiffPanel:
        return self.query_one("#repeater-diff-panel", DiffPanel)

    def _editor(self, tab_id: str | None = None) -> RequestEditor:
        tid = tab_id or self._active_tab_id
        return self.query_one(f"#req-editor-{tid}", RequestEditor)

    def _viewer(self, tab_id: str | None = None) -> ResponseViewer:
        tid = tab_id or self._active_tab_id
        return self.query_one(f"#resp-viewer-{tid}", ResponseViewer)

    # ── Module header (see pentool/tui/header.py) ─────────────────────────
    def header_spec(self) -> HeaderSpec:
        """The module strip keeps only what is not per-request.

        Send / Cancel / Follow and "send to another module" act on **one** request, so
        they live in that tab's own row (`_build_tab_ui`), not here — the rule agreed for
        BUG-22: tab actions in the tab toolbar, module actions in the module strip, the
        header shows state.
        """
        return HeaderSpec(
            actions=(
                HeaderAction("new_tab", "➕ Tab"),
                HeaderAction("close_tab", "➖ Tab"),
            ),
        )

    #: Header buttons (see `header_spec`) → methods that run them.
    ACTIONS = {
        "send": "action_send",
        "cancel": "action_cancel",
        "follow": "_header_toggle_follow",
        "decoder": "_header_send_to_decoder",
        "comparer": "_header_send_to_comparer",
        "intruder": "_send_to_intruder",
        "new_tab": "action_new_tab",
        "close_tab": "action_close_tab",
    }

    def _header_toggle_follow(self) -> None:
        """Flip redirect-following; the header render reads the flag."""
        self._follow_redirects = not self._follow_redirects

    def _header_send_to_decoder(self) -> None:
        """The action needs the active tab's text, so it cannot be a bare method name."""
        self.run_worker(self._send_to_decoder(self._get_active_text()))

    def _header_send_to_comparer(self) -> None:
        self.run_worker(self._send_to_comparer(self._get_active_text(), label="Repeater Request"))

    def header_tab_selected(self, tab_id: str) -> None:
        """Request tabs are documents — switching them stays in TabbedContent."""
        return None

    def compose(self) -> ComposeResult:
        # Send / Cancel / Follow and the sub-tab actions live in the module header
        # (`header_spec()` below) — the toolbar row is gone, request tabs stay.
        with Horizontal(id="content-row"):
            with Vertical(id="tabs-area"):
                yield self._tabs_panel
            yield DiffPanel(id="repeater-diff-panel")

    def on_mount(self) -> None:
        # Which tab counts as the untouched example one (see `TabbedContentPanel.claim_tab`).
        self._tabs_panel.set_pristine_predicate(lambda state: not (getattr(state, "request_text", "") or "").strip())
        # Load tabs from database first, then create default tab if empty
        self._load_tabs_from_db()

    def _get_api(self):
        """Return this screen's single persistent RepeaterAPI instance.

        Created lazily on first use and reused for every subsequent call
        (send, history read, auto-save) — mirrors IntruderScreen._get_api /
        ProxyService holding one HttpStorage for the app's lifetime.
        Returns None when no project DB is configured yet.
        """
        if self._repeater_api is None:
            from pentool.api.repeater_api import RepeaterAPI
            from pentool.core.config import get_config

            db_path = self._get_db_path()
            if not db_path:
                return None
            cfg = get_config()
            self._repeater_api = RepeaterAPI(
                db_path=db_path,
                timeout=cfg.request_timeout,
                verify_ssl=cfg.verify_ssl,
            )
        return self._repeater_api

    def on_unmount(self) -> None:
        """The screen is torn down: deferred tab builds and auto-save are no longer needed.

        Without the flag, `_new_tab_if_current`, queued via `call_after_refresh`,
        still managed to run once the app was already stopping and crashed it
        with an exception from `tabs.active`.
        """
        self._tearing_down = True
        self._cancel_save_workers()

    def _load_tabs_from_db(self) -> None:
        """Load saved tabs from database on mount."""
        generation = self._tabs_generation
        db_path = self._get_db_path()
        if not db_path:
            # No DB — create default tab
            self.action_new_tab()
            return

        repeater_api = self._get_api()
        if repeater_api is None:
            self.action_new_tab()
            return
        self.run_worker(self._do_load_tabs(repeater_api, generation), exclusive=False)

    async def _do_load_tabs(self, repeater_api, generation: int | None = None) -> None:
        """Load tabs from DB (generation guards against stale callbacks after project switch).

        The restore also decides which tab becomes active: the one a request was just sent
        to, else the one the user left, else the last restored (BUG-28, BUG-29).
        """
        if generation is None:
            generation = self._tabs_generation
        saved_uid = ""
        try:
            saved_uid = await self._read_active_tab_uid()
            # The set of tabs is the `repeater_tabs` table, not the send
            # history: history is append-only, and deriving tabs from it meant
            # resurrecting closed ones after a restart (F-053).
            tabs = await repeater_api.get_tabs()
            if generation != self._tabs_generation:
                return
            if not tabs:
                # Project created before the registry existed: its tabs lived
                # in the history. Build the registry from it once, otherwise
                # after the update the user would see one empty tab.
                tabs = await repeater_api.seed_tabs_from_history()
                if generation != self._tabs_generation:
                    return
            if not tabs:
                self.call_after_refresh(self._new_tab_if_current, generation, saved_uid)
                return

            for row in tabs:
                if generation != self._tabs_generation:
                    return
                # The panel assigns the tab_id and keeps `tab_uid` (the persistence
                # key): a restored tab upserts its own row instead of creating a new one.
                state = _TabState("", row["tab_name"], tab_uid=row["tab_uid"])
                state.request_text = row["request_text"] or state.request_text
                self._tabs_panel.action_new_tab(state=state)

            if not self._tabs_panel.tab_count:
                self.call_after_refresh(self._new_tab_if_current, generation, saved_uid)
            else:
                self.call_after_refresh(self._apply_pending_active_tab, saved_uid)

        except Exception:
            # The project's tabs were not restored — the user will see one empty
            # tab and conclude the data is lost. That is data loss, hence error.
            logger.error("_do_load_tabs: tabs not restored", exc_info=True)
            self.call_after_refresh(self._new_tab_if_current, generation, saved_uid)
        finally:
            self._tabs_loaded = True

    def _new_tab_if_current(self, generation: int, saved_uid: str = "") -> None:
        if generation != self._tabs_generation:
            return
        if self._tearing_down or not getattr(self, "is_attached", True):
            # The screen is already being torn down. Creating a tab here got as
            # far as `add_pane` and failed on `tabs.active` — i.e. it crashed app
            # shutdown with an exception from a deferred callback.
            return
        self.action_new_tab()
        self._apply_pending_active_tab(saved_uid)

    def _apply_pending_active_tab(self, saved_uid: str = "") -> None:
        """Make the tab that asked for it active — a sent request beats the restore.

        Order of preference: the tab a request was just sent to (`_pending_active_tab`),
        then the tab the user was on before leaving the module (`saved_uid`), then nothing
        — the restore's own last-tab choice stands.
        """
        if self._tearing_down or not self._tabs_panel.tab_count:
            return
        wanted = self._pending_active_tab
        self._pending_active_tab = None
        target = wanted or (self._tabs_panel.get_tab_id_by_uid(saved_uid) if saved_uid else None)
        if not target:
            return
        try:
            self._tabs_panel.switch_to(target)
        except Exception:  # logging-ok: the tab is gone, the restore's own choice stands
            # The tab is gone (closed/replaced by the restore): falling back to the
            # restore's choice is correct, but the reason has to stay in the log.
            logger.debug("repeater: tab %s not activated after restore", target, exc_info=True)

    async def _read_active_tab_uid(self) -> str:
        """Which tab was active when the user left this module (BUG-29)."""
        db_path = self._get_db_path()
        if not db_path:
            return ""
        try:
            from pentool.services.project_settings import get_setting

            return await get_setting(db_path, "repeater.active_tab", "") or ""
        except Exception:  # logging-ok: no setting means `no remembered tab`, not an error
            logger.debug("repeater: active tab not read", exc_info=True)
            return ""

    def _remember_active_tab(self, tab_uid: str) -> None:
        """Persist the active tab's uid (debounced only by the DB write itself)."""
        db_path = self._get_db_path()
        if not db_path:
            return

        async def _write() -> None:
            try:
                from pentool.services.project_settings import set_setting

                await set_setting(db_path, "repeater.active_tab", tab_uid)
            except Exception:  # logging-ok: losing the remembered tab only restores the default
                logger.debug("repeater: active tab not remembered", exc_info=True)

        self.run_worker(_write(), group="repeater-tab-active", exclusive=False)

    # ── Tab bodies (built by the panel) ────────────────────────────────────────

    #: Per-tab actions (buttons live in the tab's own row) → methods that run them.
    TAB_ACTIONS = {
        "send": "action_send",
        "cancel": "action_cancel",
        "follow": "action_toggle_follow",
        "decoder": "_header_send_to_decoder",
        "comparer": "_header_send_to_comparer",
        "intruder": "_send_to_intruder",
    }

    def _tab_action_button(self, action: str, label: str, tab_id: str, **kwargs) -> ToolbarButton:
        """One button of the tab's action row; `data_action` carries the verb."""
        button = ToolbarButton(label, f"rep-act-{action}-{tab_id}", **kwargs)
        button.data_action = action
        return button

    def _build_tab_actions(self, tab_id: str) -> Horizontal:
        """The row of actions that belong to this request (one tab = one request)."""
        return Horizontal(
            self._tab_action_button("send", "⚡ Send", tab_id),
            self._tab_action_button("cancel", "✖ Cancel", tab_id, classes="disabled"),
            self._tab_action_button(
                "follow",
                f"↪ Follow: {'ON' if self._follow_redirects else 'OFF'}",
                tab_id,
            ),
            self._tab_action_button("decoder", "→ Decoder", tab_id),
            self._tab_action_button("comparer", "→ Comparer", tab_id),
            self._tab_action_button("intruder", "→ Intruder", tab_id),
            classes="tab-actions-row",
            id=f"tab-actions-{tab_id}",
        )

    @on(ToolbarButton.Pressed, ".tab-actions-row ToolbarButton")
    def _on_tab_action(self, event: ToolbarButton.Pressed) -> None:
        action = event.button.data_action
        method = self.TAB_ACTIONS.get(action)
        handler = getattr(self, method, None) if method else None
        if handler is None:
            # A button without a handler is a dead control: the user clicks and nothing
            # happens, so the mismatch has to be visible in the log.
            logger.warning("repeater: tab action %r has no handler", action)
            return
        event.stop()
        handler()

    def _refresh_tab_actions(self) -> None:
        """Send↔Cancel and the Follow label follow the screen's state, per tab."""
        tab_id = self._active_tab_id
        if not tab_id:
            return
        try:
            send = self.query_one(f"#rep-act-send-{tab_id}", ToolbarButton)
            cancel = self.query_one(f"#rep-act-cancel-{tab_id}", ToolbarButton)
            follow = self.query_one(f"#rep-act-follow-{tab_id}", ToolbarButton)
        except NoMatches as exc:
            # The tab body is not built yet (or the tab just closed): the state is kept
            # in `_sending`/`_follow_redirects` and the row picks it up when it appears.
            logger.debug("repeater: tab action row not ready: %s", exc)
            return
        send.disabled = self._sending
        cancel.disabled = not self._sending
        follow.label = f"↪ Follow: {'ON' if self._follow_redirects else 'OFF'}"

    def _refresh_actions(self) -> None:
        """Module strip + the active tab's row, in one call (both read the same state)."""
        self.refresh_header()
        self._refresh_tab_actions()

    def action_toggle_follow(self) -> None:
        """Flip redirect-following for the request in this tab."""
        self._follow_redirects = not self._follow_redirects
        self._refresh_actions()

    def _build_tab_ui(self, state: _TabState, tab_id: str) -> TabPane:
        """Build one tab's whole body synchronously.

        The widgets keep their per-tab ids (`req-editor-<tab_id>` and friends), so the
        screen's lookups and the CSS did not change. The panel
        mounts this pane together with the tab — that is why the old chain of
        `call_after_refresh` builders is gone. The one thing that still has to wait is
        the editor's own TextArea: handled in `_load_request_into` when the tab is
        announced.
        """
        # The wrappers place the divider between the editors; the per-tab ids stay on the
        # panels (the screen's lookups and the CSS use them).
        # Each panel carries its own search field (BUG-33): Ctrl+F opens the one inside
        # the block the cursor is in — docked at the bottom of that panel, not in a
        # screen-wide row under the Send buttons.
        req_search = SearchBar(id=f"search-bar-{tab_id}-req", classes="repeater-search")
        resp_search = SearchBar(id=f"search-bar-{tab_id}-resp", classes="repeater-search")
        row = ResizableRow(
            Vertical(
                RequestEditor(
                    label="Request Editor",
                    role="request-editable",
                    id=f"req-editor-{tab_id}",
                ),
                req_search,
                classes="req-panel card",
                id=f"req-panel-{tab_id}",
            ),
            Vertical(
                ResponseViewer(id=f"resp-viewer-{tab_id}"),
                resp_search,
                classes="resp-panel card",
                id=f"resp-panel-{tab_id}",
            ),
            classes="req-resp-row",
            id=f"req-resp-row-{tab_id}",
        )
        # No divider between the editors and the log line: the log is one row tall by design,
        # and a resize gesture there only stole the whole height from the editors (the screen
        # "collapsed" on the first drag).
        body = Vertical(
            self._build_tab_actions(tab_id),
            row,
            Static("", classes="log-area", id=f"log-area-{tab_id}"),
            classes="tab-body",
        )
        return TabPane(state.name, body, id=tab_id)

    def _load_request_into(self, tab_id: str, state: _TabState, attempt: int = 0) -> None:
        try:
            editor = self._editor(tab_id)
        except Exception as exc:
            # The pane's editor is mounted a few frames after the tab is
            # announced. On a slow machine (CI) that is more than one
            # `call_after_refresh` — returning here dropped the tab forever
            # (no state.ui_ready, nothing saved to the registry). Wait instead
            # of guessing, same as for the not-yet-composed body below.
            if self._get_tab_state(tab_id) is not state:
                # The tab was closed while its editor was still mounting.
                return
            if attempt >= _MOUNT_ATTEMPTS:
                logger.error("repeater: tab %s editor never reachable: %s", tab_id, exc, exc_info=True)
                return
            self.call_after_refresh(self._load_request_into, tab_id, state, attempt + 1)
            return
        if not editor.content_mounted:
            # The editor widget exists but its TextArea has not been composed
            # yet — the pane's children mount after the pane itself. Loading now
            # raises `NoMatches` inside `load_raw`, which reports it as a failed
            # load and leaves the tab empty while `state.request_text` still holds
            # the request. Wait for the mount instead of guessing.
            if attempt >= _MOUNT_ATTEMPTS:
                logger.error(
                    "repeater: tab %s editor body never composed; request text not shown",
                    tab_id,
                )
                return
            self.call_after_refresh(self._load_request_into, tab_id, state, attempt + 1)
            return
        try:
            editor.load_raw(state.request_text)
        except Exception as exc:
            # The restored tab is empty even though its text sits in state —
            # i.e. auto-save worked but the load did not.
            logger.error("repeater: tab %s request text not restored: %s", tab_id, exc, exc_info=True)
        else:
            # From here the editor is the source of truth for this tab; only
            # now may its text be read back into `state.request_text`.
            state.ui_ready = True
            # The tab must survive a restart right away, not only after the first
            # edit: a row in `repeater_tabs` is what the project's set of tabs
            # is made of.
            self._auto_save_tab_to_db(state)
        # load_raw() -> TextArea.load_text() posts a Changed event; this
        # initial load must NOT mark the tab dirty. Clear it back to False
        # after the (already-scheduled) Changed handler has run.
        self.call_after_refresh(self._clear_dirty, tab_id)

    def _clear_dirty(self, tab_id: str) -> None:
        state = self._get_tab_state(tab_id)
        if state is None:
            return
        state.is_dirty = False
        self._update_tab_label(state)

    # ── TabbedContentPanel messages ────────────────────────────────────────────
    # The panel owns the widget operations; the screen owns the document data: it
    # loads the request into a freshly built editor, saves the tab being left, and
    # forgets a closed tab in the registry table.

    @on(TabbedContentPanel.TabCreated, "#repeater-tabs-panel")
    def _on_tab_created(self, event: TabbedContentPanel.TabCreated) -> None:
        state = event.tab_state
        if not isinstance(state, _TabState):
            return
        self.call_after_refresh(self._load_request_into, event.tab_id, state)

    @on(TabbedContentPanel.TabDeactivated, "#repeater-tabs-panel")
    def _on_tab_deactivated(self, event: TabbedContentPanel.TabDeactivated) -> None:
        """Save the tab being left, from the state the panel handed over.

        Reading the *active* tab here would save the new one — whose editor is not
        built yet — which is exactly the defect `test_repeater_tab_state_survives`
        was written for.
        """
        state = event.tab_state
        if isinstance(state, _TabState):
            self._save_tab_state(state)

    @on(TabbedContentPanel.TabActivated, "#repeater-tabs-panel")
    def _on_tab_activated(self, event: TabbedContentPanel.TabActivated) -> None:
        self._refresh_diff_panel_if_visible()
        state = event.tab_state
        if isinstance(state, _TabState) and state.tab_uid:
            self._active_tab_uid = state.tab_uid
            self._remember_active_tab(state.tab_uid)

    @on(TabbedContentPanel.TabClosed, "#repeater-tabs-panel")
    def _on_tab_closed(self, event: TabbedContentPanel.TabClosed) -> None:
        state = event.tab_state
        if isinstance(state, _TabState):
            self._delete_tab_from_db(state)

    def _on_tab_renamed(self, state: _TabState) -> None:
        """The panel renamed a tab: persist the name, keep the dirty marker."""
        self._auto_save_tab_to_db(state)
        self._update_tab_label(state)

    # ── Tab actions ────────────────────────────────────────────────────────────

    def action_new_tab(self) -> None:
        if self._tearing_down:
            return
        # The panel posts TabDeactivated for the outgoing tab before the new one
        # becomes active, so the tab-state rule (wiki/tui.md §11) is enforced by
        # the panel's message order instead of by the screen touching the active id.
        self._tabs_panel.action_new_tab()

    def action_close_tab(self) -> None:
        if self._tearing_down:
            return
        if not self._tabs_panel.can_close_tab:
            self.notify_user("Cannot close the last tab", severity="warning")
            return
        self._tabs_panel.action_close_tab()

    # ── Project lifecycle ──────────────────────────────────────────────────────

    async def close_storage(self) -> None:
        """Close the RepeaterAPI handle (contract: ProjectReloadable)."""
        api = self._repeater_api
        if api is None:
            return
        self._repeater_api = None
        await api.close()

    async def reset_for_new_project(self) -> None:
        """Remove all tabs and create a single clean one. Called on Ctrl+N."""
        await self._close_all_tabs()
        self.action_new_tab()

    async def reload_from_project(self, db_path: str) -> None:
        """Load the tabs from the DB. Called when opening an existing project."""
        await self._close_all_tabs()
        # Cancel any in-flight workers (auto-save, _do_load_tabs) from a
        # previous on_mount or project switch BEFORE calling switch_db().
        # switch_db() closes the old connection (close() → self._db = None),
        # and a worker still running against the old connection would hit
        # ProgrammingError('Cannot operate on a closed database.'), which
        # with exit_on_error=True (the default) propagated as a FATAL
        # exception that crashed the whole TUI. Cancelling first lets
        # CancelledError propagate through the worker instead, which Textual
        # handles silently. Mirrors IntruderScreen.reload_from_project.
        try:
            self.workers.cancel_node(self)
        except Exception:
            # A worker that outlived switch_db will touch the closed connection
            # and crash the TUI — that is exactly why cancellation comes first.
            # The crash would happen elsewhere, so the traceback is needed here,
            # where the real cause is visible.
            logger.exception("repeater: in-flight workers not cancelled")
        generation = self._tabs_generation
        # Point the persistent RepeaterAPI at the new project's DB instead of
        # constructing a fresh one — switch_db() closes the old connection
        # (reusing BaseSqliteStorage.switch_db), so no connection to the
        # previous project's file lingers across switches.
        if self._repeater_api is None:
            self._repeater_api = self._get_api()
        if self._repeater_api is not None:
            await self._repeater_api.switch_db(db_path)
        repeater_api = self._repeater_api
        self.run_worker(self._do_load_tabs(repeater_api, generation), exclusive=True)

    async def _close_all_tabs(self) -> None:
        """Remove all tabs and reset state.

        The panel awaits every `remove_pane()` — removing panes one by one without
        waiting left the internal `Tabs` updating `active` for a pane that was already
        gone (`ValueError: No Tab with id '--content-tab-tab-N'`); this surfaced on
        project reload, when the screen holds a single tab.

        `post_closed=False`: closing on a project switch means "forget the DOM", not
        "the user deleted these tabs" — the screen's TabClosed handler would otherwise
        delete the tabs it is about to reload from the database.
        """
        self._cancel_save_workers()

        self._tabs_generation += 1  # invalidate any in-flight _do_load_tabs from on_mount
        try:
            await self._tabs_panel.close_all(post_closed=False)
        except Exception as exc:
            # The panes were not removed — yet the registry below is cleared anyway,
            # so the tabs in the tree become orphans without state.
            logger.debug("repeater: panes not cleared: %s", exc)
            self._tab_registry.replace_all([])

    def _update_tab_label(self, state: _TabState) -> None:
        """Refresh the Tab widget's label: name plus the ``*`` "changed" marker.

        The step count lives on the undo button (``↶N``); the tab keeps the familiar
        ``*`` — the owner asked for it back after seeing the ``·N`` variant.
        """
        label = f"{state.name}*" if state.is_dirty else state.name
        if label == state.shown_label:
            return
        state.shown_label = label
        self._tabs_panel.update_tab_label(state.tab_id, label)

    def _undo_steps(self, tab_id: str) -> int:
        """Undo depth of the tab's request editor (0 when it is not mounted)."""
        try:
            return self._editor(tab_id).undo_steps()
        except Exception:
            return 0

    def on_text_area_changed(self, event) -> None:
        """Mark the active tab dirty ("*") when its request text changes.

        Only reacts to the editor of the CURRENTLY active tab — inactive
        tabs' TextAreas aren't edited by the user, but load_raw() on a
        background tab (e.g. project reload) would otherwise also fire this.

        The TextArea lives inside ``ContentPanel`` as ``#cp-body-widget``;
        this handler used to look for ``#editor-area``, which no widget has,
        and the resulting ``NoMatches`` was swallowed by ``except Exception``.
        The "*" marker was therefore never set (F-031), and only an e2e test
        running the real app could see it.
        """
        tab_id = self._active_tab_id
        if tab_id is None:
            return
        try:
            editor = self._editor(tab_id)
        except NoMatches:
            return
        area = editor.content_widget
        if event.text_area is not area:
            return
        state = self._get_tab_state(tab_id)
        if state is None:
            return
        was_dirty = state.is_dirty
        if state.last_sent_text is None:
            # Never sent yet — nothing to compare against, no "*" needed.
            new_dirty = False
        else:
            new_dirty = editor.get_text() != state.last_sent_text
        if new_dirty != was_dirty:
            state.is_dirty = new_dirty
        # The label carries the unsent-step count now, not just "*": refresh it on
        # every change (the DOM write is skipped when the text is the same).
        self._update_tab_label(state)
        try:
            editor.update_undo_label()
        except Exception:  # noqa: BLE001 — the button is cosmetic
            logger.debug("repeater: undo button not updated", exc_info=True)
        # If the diff panel is currently open, keep it live-updated as the
        # user types (cheap: compare() runs on small HTTP request texts).
        self._refresh_diff_panel_if_visible()

    def action_toggle_diff(self) -> None:
        """Ctrl+D — toggle the side diff panel: current editor text vs. the
        text of the tab's last successful Send."""
        try:
            panel = self._diff_panel
        except NoMatches as exc:
            # No panel — Ctrl+D will do nothing. Expected only if the screen is
            # not composed yet; `NoMatches` is exactly that case, while a typo in
            # the id would surface as `NoMatches` with a different selector.
            logger.debug("repeater: diff panel not found for toggle: %s", exc)
            return
        now_visible = panel.toggle()
        if now_visible:
            self._refresh_diff_panel_if_visible()

    def _refresh_diff_panel_if_visible(self) -> None:
        try:
            panel = self._diff_panel
        except Exception as exc:
            logger.debug("repeater: diff panel not found for refresh: %s", exc)
            return
        if "-visible" not in panel.classes:
            return
        tab_id = self._active_tab_id
        state = self._get_tab_state(tab_id) if tab_id else None
        if state is None:
            panel.clear()
            return
        sections: list[tuple[str, str | None, str]] = []
        if state.last_sent_text is not None:
            sections.append(("request", state.last_sent_text, self._current_request_text(tab_id)))
        if state.last_response_text:
            sections.append(
                ("response", state.last_response_text, self._current_response_text(tab_id) or state.response_text)
            )
        elif state.response_text:
            # One answer seen, nothing to compare it with yet.
            sections.append(("response", None, state.response_text))
        if not sections:
            panel.clear()
            self.notify_user("This tab has not been sent yet — nothing to diff", severity="warning", timeout=3)
            return
        panel.show_sections(sections)

    def _current_request_text(self, tab_id: str) -> str:
        """Text currently in the tab's request editor (empty when not mounted)."""
        try:
            return self._editor(tab_id).get_text()
        except Exception:
            logger.debug("repeater: request text not readable for %s", tab_id, exc_info=True)
            return ""

    def _current_response_text(self, tab_id: str) -> str:
        """Text currently in the tab's response viewer (empty when not mounted)."""
        try:
            return self._viewer(tab_id).get_text()
        except Exception:
            logger.debug("repeater: response text not readable for %s", tab_id, exc_info=True)
            return ""

    @staticmethod
    def _record_response_snapshot(state: _TabState, response_text: str) -> None:
        """Keep the previous answer as the diff baseline, store the new one.

        BUG-34: the diff only had the request side. The baseline is what the *next*
        response is compared to, so it is moved before the new text is stored.
        """
        previous = state.response_text
        state.response_text = response_text
        if previous and previous != response_text:
            state.last_response_text = previous

    def action_toggle_search(self) -> None:
        """Ctrl+F — open the search field inside the block the cursor is in.

        Same block open → closes; cursor moved to the other block → the field moves
        there (one field at a time).
        """
        target = self._search_target_for_focus() or self._search_target
        self._search_target = target
        try:
            bar = self._search_bar_for(target)
            other = self._search_bar_for("response" if target == "request" else "request")
        except NoMatches as exc:
            # No bar for the active tab — the tab body is not built yet; the key
            # looks dead otherwise.
            logger.debug("repeater: no search bar for %s: %s", target, exc)
            return
        if bar.display:
            bar.hide()
            return
        if other.display:
            other.hide()
        bar.set_target(target)
        bar.show()

    def on_search_bar_search(self, event: SearchBar.Search) -> None:
        """User submitted a search query via SearchBar."""
        self._search_query = event.query
        self._search_regex = event.regex
        self._run_search(event.direction)

    def on_search_bar_target_toggle(self, event: SearchBar.TargetToggle) -> None:
        """User toggled search target (Req/Resp) in SearchBar — sync state."""
        try:
            bar = self._search_bar
            self._search_target = bar._search_target
        except NoMatches as exc:
            # The search target stays as it was: the user switched Req/Resp, but
            # the search will run in the other panel — silently, which misleads.
            # The search bar is absent from the tree, the only `NoMatches` here.
            logger.debug("repeater: search target not synced: %s", exc)

    def on_search_bar_closed(self, event: SearchBar.Closed) -> None:
        self._search_matches = []
        self._search_current = 0
        # Esc closes the field — the cursor goes back to the text it was searching.
        self.call_after_refresh(self._focus_search_panel)

    def _run_search(self, direction: int = 1) -> None:
        """Find matches in the active TextArea and jump to the next one."""
        text = self._get_active_text()
        if not text or not self._search_query:
            return
        try:
            if self._search_regex:
                matches = [m.start() for m in re.finditer(self._search_query, text, re.IGNORECASE)]
            else:
                q = self._search_query.lower()
                t = text.lower()
                matches = []
                start = 0
                while True:
                    idx = t.find(q, start)
                    if idx == -1:
                        break
                    matches.append(idx)
                    start = idx + 1
        except Exception as exc:
            # An invalid regex is normal: we show "no matches". This log entry
            # tells it apart from a real search error.
            logger.debug("repeater: search pattern %r unusable: %s", self._search_query, exc)
            matches = []

        self._search_matches = matches
        if self._search_query != self._search_last_query:
            # A new query starts from the first match, not from "one past" the
            # previous position — Enter looked like it skipped the first hit.
            self._search_last_query = self._search_query
            self._search_current = -1
        if not matches:
            try:
                self._search_bar.set_count(0, 0)
            except Exception as exc:
                # The "0/0" counter was not set — the bar keeps the previous
                # "3/7" while the search is empty.
                logger.debug("repeater: search count not reset: %s", exc)
            return

        if direction == 1:
            self._search_current = (self._search_current + 1) % len(matches)
        else:
            self._search_current = (self._search_current - 1) % len(matches)

        self._jump_to_match(text, matches[self._search_current])
        try:
            self._search_bar.set_count(self._search_current + 1, len(matches))
        except Exception as exc:
            # The cursor jumped but the match number did not.
            logger.debug("repeater: search count not updated: %s", exc)

    def _get_active_text(self) -> str:
        """Text of the panel the search is pointed at (request or response)."""
        if self._active_tab_id is None:
            return ""
        try:
            panel = (
                self._viewer(self._active_tab_id)
                if self._search_target == "response"
                else self._editor(self._active_tab_id)
            )
            return panel.get_text()
        except Exception as exc:
            logger.debug("_get_active_text failed: %s", exc)
            return ""

    def _jump_to_match(self, text: str, offset: int) -> None:
        """Move the TextArea cursor to the found match."""
        if self._active_tab_id is None:
            return
        try:
            panel = (
                self._viewer(self._active_tab_id)
                if self._search_target == "response"
                else self._editor(self._active_tab_id)
            )
            area = panel.content_widget
            if not isinstance(area, TextArea):
                return
            lines = text[:offset].split("\n")
            row = len(lines) - 1
            col = len(lines[-1])
            q_len = len(self._search_query)
            end_lines = text[: offset + q_len].split("\n")
            end_row = len(end_lines) - 1
            end_col = len(end_lines[-1])
            area.move_cursor((row, col), center=True)
            area.selection = Selection((row, col), (end_row, end_col))
        except Exception as exc:
            # N matches found, but the cursor did not jump — the search looks
            # broken even though it did find something.
            logger.debug("repeater: cursor not moved to match at %d: %s", offset, exc)

    def _save_current_tab_state(self) -> None:
        """Save the active tab's request text to memory AND database."""
        tab_id = self._active_tab_id
        if tab_id is None:
            return
        state = self._get_tab_state(tab_id)
        if state is not None:
            self._save_tab_state(state)

    def _save_tab_state(self, state: _TabState) -> None:
        """Save one tab (whichever it is) from its editor into state and the database.

        Takes the state explicitly: `TabDeactivated` hands over the tab being left, and
        at that moment the registry's active id already points at the incoming tab. The
        old code read the active id here and saved the wrong tab.
        """
        if not state.ui_ready:
            # The editor for this tab does not exist yet, so `get_text()`
            # returns "" — saving it would replace the tab's own request text
            # with an empty string. A new tab is announced before its editor is
            # built; that is the path that emptied every freshly opened tab.
            return
        try:
            editor = self._editor(state.tab_id)
            state.request_text = editor.get_text()
            # Auto-save to DB (async, fire-and-forget)
            self._auto_save_tab_to_db(state)
        except Exception:
            # The tab text never reached state — switching tabs will lose it,
            # which is exactly the loss auto-save exists to prevent. Error level
            # and a traceback: data loss must not be left at debug.
            logger.error("repeater: tab %s state not saved", state.tab_id, exc_info=True)

    def _auto_save_tab_to_db(self, state: _TabState) -> None:
        """Persist one tab (upsert by `tab_uid`), fire-and-forget.

        Worker is tracked in _running_save_tasks and cancelled on
        _close_all_tabs() / reset_for_new_project() / reload_from_project()
        so that an in-flight commit doesn't hit a closed database when the
        user exits or switches projects.
        """
        try:
            repeater_api = self._get_api()
            if repeater_api is None:
                return

            order = next((i for i, t in enumerate(self._tab_registry.states) if t is state), 0)
            self._start_save_worker(
                repeater_api.save_tab(state.tab_uid, state.name, state.request_text, order),
                self._save_worker_name(f"save-{state.tab_id}"),
            )
        except Exception:
            # The tab never reached the registry: after a restart it will be
            # gone even though the user worked in it.
            logger.error("_auto_save_tab_to_db: tab not persisted", exc_info=True)

    def _delete_tab_from_db(self, state: _TabState) -> None:
        """Forget the tab in the database so it does not return on restart (F-053).

        The send history (`repeater_entries`) is deliberately left alone: it is
        a log of what was sent, not a registry of open tabs.
        """
        try:
            repeater_api = self._get_api()
            if repeater_api is None:
                return
            self._start_save_worker(
                repeater_api.delete_tab(state.tab_uid),
                self._save_worker_name(f"delete-{state.tab_id}"),
            )
        except Exception as exc:
            logger.debug("_delete_tab_from_db: %s", exc)

    def _get_tab_state(self, tab_id: str) -> _TabState | None:
        return self._tab_registry.get(tab_id)

    def action_send(self) -> None:
        if self._sending:
            return
        tab_id = self._active_tab_id
        if tab_id is None:
            return
        try:
            editor = self._editor(tab_id)
            raw = editor.get_text()
        except NoMatches as exc:
            # Send was pressed but the editor is not in the tree (tab not
            # mounted) — the request was not read, so there is nothing to send.
            logger.debug("repeater: editor not found for send: %s", exc)
            self.notify_user("Could not read the request — see the log", severity="error")
            return
        except Exception:
            # Same outcome, different cause: the text could not be read from an
            # editor that was found. To the user it is still "not read", but we
            # need a traceback — this is a defect, not an unmounted panel.
            logger.exception("repeater: request text not read for send")
            self.notify_user("Could not read the request — see the log", severity="error")
            return
        if not raw.strip():
            return
        self._sending = True
        self._set_status("Sending...")
        # Send/Cancel live in the header now: redraw instead of poking buttons
        # that are no longer in this screen's DOM.
        self._refresh_actions()
        self.run_worker(self._do_send(tab_id, raw), exclusive=False, name="repeater-send")

    def action_cancel(self) -> None:
        """Cancel the in-flight send (Cancel header button)."""
        # `cancel_group` is a no-op when nothing is running, so no try/except.
        self.workers.cancel_group(self, "repeater-send")
        self._sending = False
        self._set_status("Cancelled")
        self._refresh_actions()

    async def _do_send(self, tab_id: str, raw: str) -> None:
        repeater_api = self._get_api()
        service = RepeaterService(repeater_api=repeater_api)

        state = self._get_tab_state(tab_id)
        tab_name = state.name if state else "Tab"

        resp, elapsed_ms, error = await service.send_request(
            raw, tab_name=tab_name, follow_redirects=self._follow_redirects
        )

        if error:
            self._set_status(f"[red]{error}[/red]")
            self._sending = False
            return

        if resp is None:
            self._set_status("[red]Error: empty response[/red]")
            self._sending = False
            return

        # The configured payload marker is what makes a reflection visible: the
        # response is loaded with the marker highlighted and the view jumps to it
        # (BUG-36).
        prefix = ""
        try:
            from pentool.core.config import get_payload_prefix

            prefix = get_payload_prefix()
        except Exception:
            logger.debug("repeater: payload prefix not read", exc_info=True)

        try:
            viewer = self._viewer(tab_id)
            viewer.load_response(resp, highlight_terms=[prefix] if prefix else None)
            if prefix:
                viewer.scroll_to_match(prefix)
        except Exception as exc:
            # The request went out and a response came back, but the panel did not show
            # it — from outside that is "Send is broken" while the status bar says HTTP 200.
            logger.debug("repeater: response not shown for tab %s: %s", tab_id, exc)

        # Successful send — snapshot the sent text and reset the step counter.
        if state is not None:
            state.last_sent_text = raw
            state.is_dirty = False
            self._record_response_snapshot(state, self._current_response_text(tab_id))
            self._update_tab_label(state)

        self._set_status(f"[green]HTTP {resp.status}[/green] — {len(resp.body)} bytes — {elapsed_ms}ms")
        self._sending = False
        self._refresh_actions()
        self.notify_user(f"HTTP {resp.status} — {elapsed_ms}ms", timeout=2)
        await service.close()

    def on_worker_state_changed(self, event) -> None:
        from textual.worker import WorkerState

        if getattr(event.worker, "name", None) != "repeater-send":
            return
        if event.state in (WorkerState.SUCCESS, WorkerState.CANCELLED, WorkerState.ERROR):
            # No `if self._sending` guard: the success path in `_do_send` clears
            # the flag BEFORE this event, so the Send button stayed grey forever
            # (exactly what shows up in manual testing).
            self._sending = False
            # Send/Cancel are header buttons now: one redraw resets both.
            self._refresh_actions()

    def action_clear(self) -> None:
        tab_id = self._active_tab_id
        if tab_id is None:
            return
        try:
            self._editor(tab_id).clear()
            self._viewer(tab_id).clear()
        except NoMatches as exc:
            # The status below says "Cleared" while the old request stays on
            # screen — a direct contradiction between word and deed. The panels
            # are absent from the tree, i.e. the tab is not mounted.
            logger.debug("repeater: tab %s not cleared: %s", tab_id, exc)
        self._set_status("Cleared")

    def _send_to_intruder(self) -> None:
        try:
            from pentool.tui.messages import SendToIntruder

            text = self._get_active_text()
            if not text:
                self.notify_user("No request text to send", severity="warning")
                return
            self.app.post_message(SendToIntruder(text))
        except Exception as exc:
            self.err(exc, "Could not send to Intruder")

    def load_request(self, raw: str) -> None:
        """Load a request into the active tab."""
        if self._active_tab_id is None:
            return
        try:
            editor = self._editor(self._active_tab_id)
            editor.load_raw(raw)
        except Exception:
            # The request was not loaded — the tab keeps the previous text, while
            # the user believes the new one was sent. Data loss → error.
            logger.error("repeater: request not loaded into tab %s", self._active_tab_id, exc_info=True)

    def load_request_in_new_tab(self, raw: str) -> None:
        """Open a new tab and load `raw` into it, leaving the current tab alone.

        The request goes into the *new* tab's state, and the panel's activation path
        (`_load_request_into`) shows it once the editor body is composed. The previous
        implementation loaded "into the latest active tab" after a fixed 0.12 s timer: the
        activation could move the focus first, and the request then landed in the tab the
        user was working in while the new tab stayed empty — exactly "Send to Repeater opens
        a tab without the request".
        """
        # The example tab the module opens with is scaffolding, not a document: a request
        # sent from Proxy takes its place instead of landing in a second, inactive tab.
        tab_id = self._tabs_panel.claim_or_create(self._tabs_panel.action_new_tab)
        state = self._tabs_panel.get_state(tab_id)
        if state is None:
            logger.warning("repeater: new tab %s has no state; request not loaded", tab_id)
            return
        state.request_text = raw
        # The tab must end up active: on a just-mounted screen the DB restore finishes
        # later and would otherwise leave the user on the example tab (BUG-28).
        self._pending_active_tab = tab_id
        if self._tabs_loaded:
            self._apply_pending_active_tab("")

    def _set_status(self, msg: str) -> None:
        try:
            bar = self._status_bar
            bar.update(msg)
        except Exception as exc:
            # The status bar is the only place showing "Sending…", the HTTP code
            # and send errors. Losing it makes the screen mute.
            logger.debug("repeater: status bar not updated: %s", exc)

    # ── context menu ───────────────────────────────────────────────────────────

    def on__base_http_widget_context_menu_request(self, event) -> None:
        """Ctrl+click / right-click on any _BaseHttpWidget → context menu."""
        self.cm_open_text_menu(event.screen_x, event.screen_y)

    def _cm_get_raw_request(self) -> str:
        """Raw HTTP from the active RequestEditor."""
        tab_id = self._active_tab_id
        if not tab_id:
            return ""
        try:
            return self._editor(tab_id).get_text()
        except Exception as exc:
            # An empty string is returned — the menu items will send "nothing",
            # and that will look like the app refusing.
            logger.debug("repeater: request text not read for context menu: %s", exc)
            return ""

    # ── Hotkey action methods ───────────────────────────────────────────

    def action_next_tab(self) -> None:
        """Switch to the next tab (ctrl+tab)."""
        ids = self._tab_registry.ids
        if len(ids) < 2:
            return
        current = self._tab_registry.active_id or ids[0]
        idx = ids.index(current) if current in ids else 0
        next_id = ids[(idx + 1) % len(ids)]
        try:
            self._tabs_w.active = next_id
        except NoMatches as exc:
            # Ctrl+Tab did not switch the tab — the key looks dead; the tab strip
            # is not in the tree.
            logger.debug("repeater: next tab not activated: %s", exc)

    def action_send_to_scanner(self) -> None:
        """Send the active request to Scanner."""
        text = self._get_active_text()
        if not text:
            self.notify_user("No request text to send", severity="warning")
            return
        from pentool.tui.messages import SendToScanner

        self.app.post_message(SendToScanner(text))

    def action_open_in_browser(self) -> None:
        """Open the request URL in the default browser."""
        text = self._get_active_text()
        if not text:
            self.notify_user("No request to open", severity="warning")
            return
        from pentool.utils.parser import ParsedRequest

        parsed = ParsedRequest.from_raw(text)
        if parsed and parsed.url:
            import webbrowser

            webbrowser.open(parsed.url)
