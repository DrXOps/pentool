"""Main Pentool TUI application built on Textual."""

from __future__ import annotations

import asyncio
import os
import signal
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from textual import on
from textual.app import App, ComposeResult, InvalidThemeError
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import Checkbox, ContentSwitcher, Static

from pentool import __version__
from pentool.api.proxy_api import InterceptedRequest, ProxyAPI
from pentool.core.activity import set_activity
from pentool.core.config import get_config
from pentool.core.event_bus import get_event_bus
from pentool.core.events import (
    FindingDiscovered,
    PassiveScanToggled,
    ProxyRequestCaptured,
    ProxyRequestCompleted,
    ReconDiscovered,
    ScanFinished,
    ScanProgressEvent,
    ScanStarted,
)
from pentool.core.logging import get_logger, setup_logging
from pentool.proxy.client import ProxyClient
from pentool.services.project_settings import init_project_db
from pentool.services.proxy_service import ProxyService
from pentool.tui import module_catalog
from pentool.tui.header import HeaderProvider
from pentool.tui.hotkeys import build_status_bar_markup, registry
from pentool.tui.hotkeys.defaults import build_global_bindings
from pentool.tui.messages import (
    ConfigChanged,
    ModuleSelected,
    ProxyLoadProject,
    ProxyRequestAdded,
    ProxyRequestDone,
    SendHostToScanner,
    SendRequestToScanner,
    SendToIntruder,
    SendToRepeater,
    SendToScanner,
    SendToTarget,
    SendUrlToTarget,
    SyncScopeToProxy,
    SyncScopeToTarget,
)
from pentool.tui.mixins.app_mixin import AppMixin
from pentool.tui.mixins.events_handlers import ProxyEventHandlersMixin
from pentool.tui.mixins.notifications import NotificationsMixin
from pentool.tui.mixins.notify import NotifyMixin
from pentool.tui.mixins.project_autosave import ProjectAutoSaveMixin
from pentool.tui.mixins.proxy_runtime import ProxyRuntimeMixin
from pentool.tui.mixins.terminal_opacity_mixin import TerminalOpacityMixin
from pentool.tui.mixins.collab_mixin import CollabMixin
from pentool.tui.screen_lifecycle import SCREEN_ID_PREFIX, LazyScreenManager, ScreenNotMounted
from pentool.tui.screen_registry import get_screen_class
from pentool.tui.screens import DashboardScreen
from pentool.tui.widgets.keyhintbar import SCOPE_GLOBAL, SCOPE_MODULE, module_label, render_global_entry
from pentool.tui.widgets.module_tabs import ModuleTabs
from pentool.tui.widgets.statusbar import StatusBar
from pentool.tui.widgets.toolbar_button import ToolbarButton
from pentool.utils.custom_headers import get_headers, lightpanda_args

if TYPE_CHECKING:
    # Annotation-only: the in-process proxy is imported on demand (see
    # `pentool/api/proxy_api.py`) because the default daemon engine never needs
    # it in this process.
    from pentool.api.proxy_api import ProxyServer

logger = get_logger(__name__)


def module_id_hint(screen: Any) -> str:
    """The screen's id without the `screen-` prefix, for log lines."""
    return str(getattr(screen, "id", "") or type(screen).__name__)


def _blend_hex(hex_color: str, base_hex: str, opacity: float) -> str:
    """Opaque blend of *hex_color* over *base_hex* at *opacity* (terminal has no alpha)."""
    from textual.color import Color, ColorParseError

    try:
        top = Color.parse(hex_color)
        base = Color.parse(base_hex)
    except ColorParseError:
        logger.debug("blend_hex: unparseable colour %r / %r", hex_color, base_hex)
        return hex_color
    tr, tg, tb = top.rgb
    br, bg, bb = base.rgb
    a = min(1.0, max(0.0, opacity))
    r = round(tr * a + br * (1 - a))
    g = round(tg * a + bg * (1 - a))
    b = round(tb * a + bb * (1 - a))
    return f"#{r:02x}{g:02x}{b:02x}"


# Nicer checkbox glyph applied project-wide — Checkbox is a subclass of
# ToggleButton, whose BUTTON_LEFT/INNER/RIGHT class attributes control the
# rendered glyph. Overriding them here (once, at import time) changes every
# Checkbox instance across all screens without touching each screen's CSS —
# previously every screen used Textual's default "▐X▌" look, which several
# screens then had to fight with ad-hoc height/margin overrides.
Checkbox.BUTTON_LEFT = "["
Checkbox.BUTTON_INNER = "✓"
Checkbox.BUTTON_RIGHT = "]"


def _setup_faulthandler(log_file: str) -> None:
    """Install faulthandler to dump thread stacks on crash (best-effort)."""
    try:
        import faulthandler
        import signal as _signal

        path = str(log_file)
        try:
            _fh = open(path, "a", buffering=1)
        except OSError:
            # Fall back to stderr if the configured log path isn't writable.
            _fh = None
        faulthandler.enable(file=_fh, all_threads=True) if _fh is not None else faulthandler.enable(all_threads=True)
        for _sig in (_signal.SIGUSR1, _signal.SIGUSR2):
            try:
                # chain=False deliberately: faulthandler prints the stacks and
                # swallows the signal, so `kill -USR1 <pid>` is a pure on-demand
                # dump that does NOT terminate the process (chain=True would
                # re-raise to the default SIG_DFL and kill it).
                (
                    faulthandler.register(
                        _sig,
                        file=_fh,
                        chain=False,
                        all_threads=True,
                    )
                    if _fh is not None
                    else faulthandler.register(_sig, chain=False, all_threads=True)
                )
            except (ValueError, OSError):
                pass
    except Exception as exc:
        # faulthandler is "just in case" diagnostics: its absence must not
        # block startup, but staying silent about it is not allowed either (ADR-6).
        logger.debug("faulthandler setup skipped: %s", exc)


def _release_pyarrow_thread() -> None:
    """Let pyarrow's jemalloc arena release its worker thread immediately.

    pyarrow starts a non-daemon thread that otherwise lives until ``os._exit``,
    which makes a plain quit hang for a moment. The call is best-effort and has
    exactly two expected refusals: pyarrow is not installed (``ImportError`` —
    it is an optional dependency of the payload engine) and the wheel was built
    without jemalloc (``ArrowNotImplementedError``, a ``RuntimeError``). Both
    are named here instead of a blanket ``except Exception``: a signature change
    in pyarrow must fail loudly rather than be filed under "no jemalloc".
    """
    try:
        import pyarrow as pa

        pa.jemalloc_set_decay_ms(0)
    except (ImportError, RuntimeError) as exc:
        # The pyarrow thread will live until os._exit — the exit is delayed for a
        # moment rather than broken; the log entry explains why the delay exists.
        logger.debug("jemalloc decay not configured: %s", exc)


class PentoolApp(
    TerminalOpacityMixin,
    CollabMixin,
    NotificationsMixin,
    ProxyRuntimeMixin,
    ProxyEventHandlersMixin,
    ProjectAutoSaveMixin,
    AppMixin,
    NotifyMixin,
    App,
):
    """Main Pentool TUI application."""

    TITLE = "Pentool"
    SUB_TITLE = "Web Security Testing"

    CSS = (Path(__file__).parent / "app.tcss").read_text(encoding="utf-8")

    #: Textual 8 defaults `Widget.ALLOW_SELECT` to True, so *any* mouse drag —
    #: starting on a button, a table row, a card or a tab — starts a screen-level
    #: text selection that keeps extending while the pointer moves. In an
    #: app-like TUI that reads as "text got selected although I never clicked
    #: into a text field" (owner report 2026-12-04), and a lost `MouseUp`
    #: leaves the highlight following the bare pointer.
    #:
    #: Selection inside `TextArea` is its own widget-internal mechanism and is
    #: not affected: Ctrl+A / Shift+arrows / dragging in an editor still select,
    #: and every panel has an explicit Copy button for log text.
    ALLOW_SELECT = False

    BINDINGS = []

    def __init__(self, *, now: Callable[[], datetime] | None = None) -> None:
        """``now`` is the clock seam for snapshot tests.

        The status bar shows the wall clock, so nothing that renders it can be
        byte-stable across two runs. Tests pass a frozen clock here instead of
        normalising timestamps out of the resulting SVG — a normalising regex
        would also hide a change to the time format itself.
        """
        super().__init__()
        self._now: Callable[[], datetime] = now or datetime.now
        self._bindings = build_global_bindings()
        self._cfg = get_config()
        # Proxy backend: 'daemon' (default, isolated subprocess via ProxyClient)
        # or 'memory' (legacy ProxyServer on a daemon thread). Selected from
        # config.proxy_engine so the isolated path can be reverted instantly.
        self._proxy_engine: str = getattr(self._cfg, "proxy_engine", "daemon")
        self._proxy: ProxyServer | ProxyClient | None = None
        self._proxy_api: ProxyAPI = ProxyAPI()
        # Built here, not in on_mount: ProxyService's constructor touches no
        # event loop (only the storage is opened, later, in init_storage), so
        # the screen can receive it through its constructor instead of having
        # its private field assigned from outside (REPORT.md F-012).
        self._proxy_service: ProxyService = ProxyService(
            proxy_api=self._proxy_api,
            db_path=self._cfg.db_path,
            event_bus=get_event_bus(),
            on_storage_error=self._on_storage_error,
        )
        self._proxy_thread: threading.Thread | None = None
        self._proxy_loop: asyncio.AbstractEventLoop | None = None
        self._active_module = "dashboard"
        #: User-dragged split sizes, so they survive a lazy tab body remount:
        #: `{"ScreenClass:handle-id": (left_fr, right_fr)}` (see ResizeHandle).
        self._split_weights: dict[str, tuple[int, int]] = {}
        #: Recon findings buffered for the Dashboard feed (see `_flush_recon_feed`).
        self._recon_feed_pending: list[str] = []
        self._recon_feed_timer: object | None = None
        #: Debounce for repainting a mounted Target tree after a Recon find.
        self._target_refresh_timer: object | None = None
        # Hints row state: which scope is shown and which module's keys they are.
        # One row with a switch instead of two fixed rows (see `_render_hints`).
        self._hints_scope: str = SCOPE_MODULE
        self._hints_module: str = "dashboard"
        #: Screen that currently owns the module header (row 2 + row-1 state).
        self._header_provider: HeaderProvider | None = None
        self._project_path: str | None = None
        self._project_loaded: bool = False  # Flag: project created or opened
        self._skip_project_guard: bool = False  # True in tests to bypass the guard
        #: `--no-browser` path (set explicitly, or implied by `_pending_start_browser`
        #: being False with `--url`): seed the target and make ONE plain HTTP request
        #: through the proxy. Without this the seed skipped the fetch entirely and
        #: opened the project with an empty HTTP History.
        self._pending_start_plain_http: bool = False
        # Protection against message storm: set of pending req_ids for deduplication.
        # Guarded by a Lock because it is read/written from both the TUI event
        # loop thread and the proxy's reader thread (via EventBus callbacks).
        self._pending_done_ids: set[str] = set()
        self._pending_done_lock: threading.Lock = threading.Lock()
        # Set when a deliberate quit (action_quit / Ctrl+Q) is underway, so the
        # exit log in _on_exit_app can tell a normal shutdown from a crash.
        # Reset per run() naturally since a fresh app instance is created per launch.
        self._is_quitting = False
        # Diagnostic: patched below to capture the call-site of app.exit() so the
        # "run() returned cleanly" dump in __main__.py can cross-reference who
        # requested the exit. Textual's App.exit() does NOT raise anything that
        # escapes run() — it sets an internal flag and the event loop winds down
        # naturally.  Without a probe, the "clean return" case (no exception =>
        # no traceback) has no way to name the caller.
        # _exit_caller_stack removed — was dead code (always empty, no writer)
        # Cached module screens + last time we re-resolved them. Live proxy
        # traffic calls on_proxy_request_* / on_send_to_target *per request*;
        # each call used to do a fresh `query_one(SCREEN_*)`. When a module
        # screen wasn't mounted (other tab, being torn down), that became a
        # query_one → NoMatches → try/except → log-log-log on EVERY request —
        # under a wall of traffic this alone pegged the CPU (~25%) with the UI
        # already gone. Cache the resolved screen and only re-resolve on a slow
        # interval, so a missing screen degrades to a quiet no-op instead of a
        # per-request hunt.
        self._proxy_screen = None
        self._target_screen = None
        # Vim-style key sequences: "g" prefix for Proxy sub-tabs
        # Shift+p then h/i/w → proxy HTTP/Intercept/WS
        self._key_seq_state: str = ""
        self._key_seq_time: float = 0.0
        self._key_seq_timeout: float = 1.0  # one second to enter the second key
        # Project auto-save (Block 3.3)
        from textual.timer import Timer as _Timer

        self._auto_save_timer: "_Timer | None" = None
        # Project management — extracted to keep app.py focused on Textual wiring
        from pentool.tui.project_manager import ProjectManager

        self._pm = ProjectManager(self)
        # Module screens are mounted on demand and dropped when left behind; the
        # manager owns that policy, this app owns the DOM side (ScreenHost below).
        # The reload callback is the project manager: a screen that went stale
        # while it lived nowhere is refreshed by the same code the project switch
        # uses. `keep_alive` is empty on purpose — every extra mounted screen
        # costs about five message dispatches per interaction.
        self._screens = LazyScreenManager(
            self,
            registry=get_screen_class,
            keep_alive=frozenset(),
            # One spare screen: coming back to where you were skips the re-mount at the
            # price of ~50-110 ms on every action while two screens are mounted (measured
            # 2026-11-20). Keeping three did NOT help the 669 ms median of a repeat switch
            # (2026-11-26: 633 ms, inside noise) — that time is painting, not mounting.
            keep_recent=1,
            reload=self._reload_mounted_screen,
        )
        # Shared "is a crawl in progress" state. There is no dedicated
        # SpiderScreen/module-tab anymore — crawling runs only from
        # TargetScreen's "Crawl scope"/"Crawl selected host" triggers
        # (which build their own SpiderAPI instance — see
        # TargetScreen._crawl_hosts_worker). A counter (not a bool) because
        # _crawl_hosts_worker can in principle be re-triggered while a
        # previous one is still finishing up; ActivityIndicator's Spider
        # glyph reads this via is_spider_active().
        self._spider_active_count: int = 0
        #: Set once a fatal exception has been reported to the server. A crash
        #: inside a handler can repeat on every message pump iteration; the
        #: report must leave once per process, not once per loop tick.
        self._fatal_crash_reported: bool = False

    def get_css_variables(self) -> dict[str, str]:
        """Opaque-blended theme surfaces when `ui_opacity` < 1 (Settings → Interface).

        Terminals drop alpha, so translucency is simulated: `background` becomes an
        opaque backdrop and `surface`/`panel`/`boost` are mixed toward it.
        """
        variables = super().get_css_variables()
        try:
            from pentool.core.config import get_config

            opacity = float(getattr(get_config(), "ui_opacity", 0.85))
        except Exception:
            # An unreadable config means the default look, not a crash on startup.
            logger.debug("get_css_variables: ui_opacity not read, using default", exc_info=True)
            opacity = 0.85
        opacity = min(1.0, max(0.5, opacity))
        if opacity < 0.999:
            variables = dict(variables)
            dark = True
            raw_bg = variables.get("background")
            if isinstance(raw_bg, str):
                try:
                    from textual.color import Color, ColorParseError

                    br, bg_, bb = Color.parse(raw_bg).rgb
                    dark = (br + bg_ + bb) < 300
                except ColorParseError:
                    logger.debug("get_css_variables: unparseable background %r", raw_bg)
            backdrop = "#0a0a0a" if dark else "#f5f5f5"
            variables["background"] = backdrop
            for key in ("surface", "panel", "boost"):
                raw = variables.get(key)
                if isinstance(raw, str):
                    variables[key] = _blend_hex(raw, backdrop, opacity)
        return variables

    def apply_ui_opacity(self) -> None:
        """Re-render CSS after ui_opacity changed (Settings → Interface)."""
        self.refresh_css(animate=False)

    def spider_crawl_started(self) -> None:
        """Call when any crawl begins — keeps ActivityIndicator's Spider
        glyph in sync regardless of which screen initiated the crawl."""
        self._spider_active_count += 1
        set_activity("spider", True)

    def spider_crawl_finished(self) -> None:
        """Call when a crawl started via spider_crawl_started() ends (success,
        error, or stop) — never let the counter go negative even if start/end
        calls end up mismatched somewhere."""
        self._spider_active_count = max(0, self._spider_active_count - 1)
        set_activity("spider", self._spider_active_count > 0)

    def is_spider_active(self) -> bool:
        return self._spider_active_count > 0

    def notify(
        self,
        message: str,
        *,
        severity: str = "information",
        title: str | None = None,
        timeout: int | None = None,
        markup: bool = False,
    ) -> None:
        """Override Textual App.notify — log error notifications to pentool.log.

        ``markup`` defaults to ``False`` here, unlike Textual. Notification text
        is almost always data from outside — an exception message from ``err()``,
        a URL, a filename, a license-server reply — and Rich markup in it either
        raises ``MarkupError`` or turns into a ``[link=javascript:…]`` link. A
        caller that really wants styling passes ``markup=True`` and escapes its
        own values (:func:`pentool.tui.markup.esc`).
        """
        if severity == "error":
            logger.error("UI NOTIFICATION: [%s] %s", severity, message)
        super().notify(message, severity=severity, title=title, timeout=timeout, markup=markup)

    def _handle_exception(self, error: Exception) -> None:
        """Catch fatal exceptions — log before passing to Textual."""
        import traceback

        logger.error(
            "FATAL EXCEPTION: %s\n%s",
            error,
            "".join(traceback.format_exception(type(error), error, error.__traceback__)),
        )
        # Additionally dump EVERY thread's Python stack — a module screen can
        # be torn down by Textual after a fatal error, and the plain traceback
        # above loses what the other threads (proxy loop, aiosqlite) were doing
        # at the moment the app collapsed. All-threads dump is what shows the
        # actual trigger ("TUI just vanished" hunting).
        try:
            import faulthandler
            import io

            _buf = io.StringIO()
            faulthandler.dump_traceback(file=_buf, all_threads=True)
            logger.error(
                "APP: --- fatal all-thread dump begin ---\n%s\n--- fatal all-thread dump end ---",
                _buf.getvalue(),
            )
        except Exception as exc:
            # Silence here would be the worst option: this dump is attached exactly
            # to the crash that cannot be caught, so its absence has to be visible
            # in the log instead of being hunted for by eye.
            logger.debug("APP: all-thread dump failed: %s", exc)
        # Send the report to the licence/crash worker *before* Textual tears the
        # app down: until 2026-11-23 a TUI crash only reached the local journal,
        # so the developer never learned about it. Blocking at most ~3 s while the
        # app is already dying is the right trade — an unsent crash is lost for good.
        self._report_fatal_crash(error)
        super()._handle_exception(error)

    def _report_fatal_crash(self, error: Exception) -> None:
        """Post a fatal TUI exception to the crash endpoint (once per run).

        Runs in a worker thread: `crash_reporter.send_crash` builds its own event
        loop, and the TUI already has one running in this thread. The thread is
        joined with a timeout because the app is about to exit — a slow network
        must not keep the terminal hostage.
        """
        if self._fatal_crash_reported:
            return
        self._fatal_crash_reported = True

        import threading

        def _send() -> None:
            try:
                from pentool.core.crash_reporter import send_crash

                send_crash(error, source="tui")
            except Exception:
                # The reporter itself failing must never mask the original crash.
                logger.warning("APP: TUI crash report not sent", exc_info=True)

        try:
            worker = threading.Thread(target=_send, name="pentool-crash-report", daemon=True)
            worker.start()
            worker.join(timeout=self._CRASH_REPORT_JOIN_TIMEOUT)
            if worker.is_alive():
                # The report is optional, the exit is not: leave the daemon thread
                # behind rather than freeze a dying UI. Keep the traceback locally
                # so the slow-network case does not lose it either.
                logger.warning("APP: TUI crash report still in flight after 3 s — saved locally instead")
                try:
                    from pentool.core.crash_reporter import _save_local_crash

                    _save_local_crash(error)
                except Exception:
                    logger.debug("APP: local crash dump not written", exc_info=True)
        except Exception:
            logger.warning("APP: TUI crash report could not start", exc_info=True)

    @staticmethod
    def _guard_forward_event() -> None:
        """Monkey-patch Textual Screen._forward_event to degrade layout-race crash to no-op."""
        try:
            import textual.screen as _tss

            if getattr(_tss.Screen, "_pentool_guard_done", False):
                return
            _tss.Screen._pentool_guard_done = True

            def _is_layout_race(exc: BaseException) -> bool:
                """True if *exc* is the known 'widget layout changed under the
                mouse' race, which must degrade to a no-op rather than kill the
                TUI (the "TUI just vanished" class)."""
                if isinstance(exc, AttributeError):
                    return "has no attribute 'region'" in str(exc)
                # textual.errors.NoWidget — hover under a coordinate that no
                # longer has a widget (history table rebuilt under traffic).
                if type(exc).__name__ == "NoWidget":
                    return True
                return False

            # 1) Guard Screen._forward_event (mouse dispatch) against the
            #    parent.region dereference race.
            _orig_fwd = _tss.Screen._forward_event

            def _guarded_fwd(self, event) -> None:
                try:
                    _orig_fwd(self, event)
                except Exception as _e:  # noqa: BLE001
                    if _is_layout_race(_e):
                        return
                    raise

            _guarded_fwd.__name__ = "_forward_event"
            _guarded_fwd.__qualname__ = "Screen._forward_event"
            _tss.Screen._forward_event = _guarded_fwd

            # 2) Guard Screen._handle_mouse_move against NoWidget (hover under a
            #    coordinate with no widget while the layout is being refreshed).
            if hasattr(_tss.Screen, "_handle_mouse_move"):
                _orig_mm = _tss.Screen._handle_mouse_move

                def _guarded_mm(self, event) -> None:
                    try:
                        _orig_mm(self, event)
                    except Exception as _e:  # noqa: BLE001
                        if _is_layout_race(_e):
                            return
                        raise

                _guarded_mm.__name__ = "_handle_mouse_move"
                _guarded_mm.__qualname__ = "Screen._handle_mouse_move"
                _tss.Screen._handle_mouse_move = _guarded_mm

            logger.debug("APP: Screen mouse-dispatch guarded against layout races")
        except Exception as exc:
            # The patch is not required for operation, but if it did not install,
            # the mouse will crash on the layout race just as it did before it,
            # and this is the only trace that makes that understandable.
            logger.debug("APP: layout-race guard not installed: %s", exc)

    def compose(self) -> ComposeResult:
        # One rounded frame around the whole window: the module strip, the
        # content and the bottom hints are blocks of the same card language
        # (`round $foreground`, the frame the inner cards use) instead of a flat
        # strip on top and a differently shaded strip at the bottom. Cost: two
        # rows and two columns — see `#app-shell` in app.tcss.
        with Vertical(id="app-shell"):
            # Row 1 of the module header: the module tabs and, on the right, the
            # active module's state (`○ Proxy on`, `▮▮ 2`) — see `pentool/tui/header.py`.
            with Horizontal(id="module-bar"):
                yield ModuleTabs(id="module-tabs")
            # Row 2: actions of the active sub-tab, sub-tab chips, then the
            # module state (`○ Proxy`), rare actions and the `⋯` menu on the
            # right. State sits here rather than on row 1 because with twelve
            # module tabs there is no room left on 120 columns; when Decoder /
            # Comparer / Sequencer merge into `Utils` (plan-redesign stage 4) the
            # state moves up to row 1, exactly as in the approved mockup.
            with Horizontal(id="module-header"):
                with Horizontal(id="hdr-actions"):
                    for slot in range(1, 10):
                        yield ToolbarButton("", f"hdr-act-{slot}", classes="hdr-act disabled")
                with Horizontal(id="hdr-tabs"):
                    for slot in range(1, 6):
                        yield ToolbarButton("", f"hdr-tab-{slot}", classes="hdr-tab disabled")
                with Horizontal(id="hdr-state"):
                    for slot in range(1, 4):
                        yield ToolbarButton("", f"hdr-state-{slot}", classes="hdr-state disabled")
                    yield Static("", id="hdr-counters")
                with Horizontal(id="hdr-more-zone"):
                    yield ToolbarButton("⋯", "hdr-more", classes="hdr-more disabled")
            # Only the start screen is mounted. The other module screens are
            # created on first use and dropped when the user leaves them — see
            # `tui/screen_lifecycle.py`: with all thirteen mounted (~1600 widgets)
            # the idle/refresh sweep Textual runs on every action cost about a
            # second per click; with one mounted it is ~0.3 s (measured 2026-11-20).
            with ContentSwitcher(initial="screen-dashboard"):
                yield DashboardScreen(id="screen-dashboard")
            # Footer and StatusBar both used to `dock: bottom` independently —
            # in Textual, multiple independently-docked widgets at the same
            # edge don't stack, they all pin to the same row and overlap each
            # other (whichever was composed last wins the pixels). That's why
            # StatusBar (and, inside it, the new ActivityIndicator) never
            # rendered — Footer, composed after it, was drawn on top and
            # covered it completely. Wrapping both in one docked container
            # lets them lay out normally (one above the other) inside it.
            with Vertical(id="bottom-dock"):
                # Hints row: a Global/Module switch followed by the keys of the
                # selected scope. One row instead of the former two fixed rows —
                # the switch changes the content, so the footer keeps its height.
                with Horizontal(id="hints-row"):
                    yield ToolbarButton("Global", "hints-global")
                    yield ToolbarButton("Module", "hints-module")
                    yield Static("", id="hints-text")
                yield StatusBar(id="statusbar", now=self._now)

    def _freeze_gc_after_startup(self) -> None:
        """Move the mounted object graph to the permanent generation.

        Measured: 400 collections in a short session, six of them pausing >10 ms with a
        worst case of ~58 ms in the middle of a module switch. The collector rescans
        screens, tables and style objects that live for the whole process. `gc.freeze()`
        marks what is alive now as permanent, so those scans stop paying for it.
        Called once, after the first frame.
        """
        import gc

        try:
            before = gc.get_count()
            gc.freeze()
            logger.debug("gc: frozen after startup (count before: %s)", before)
        except Exception:  # noqa: BLE001 - a GC hint must never break startup
            logger.debug("gc: freeze failed", exc_info=True)

    async def on_mount(self) -> None:
        # Same clock as the package import and `__main__`: the log then reads as
        # one timeline from "process started" to "first paint", which is what the
        # 10-seconds-to-dashboard complaint needs in order to be attributed.
        from pentool._startup_clock import mark as _startup_mark

        _startup_mark("on_mount begin")
        setup_logging(self._cfg.log_file, self._cfg.log_level)
        _setup_faulthandler(self._cfg.log_file)
        self._guard_forward_event()
        # Point the hints row at the starting module (dashboard).
        self._hints_module = "dashboard"
        self._render_hints()
        self.call_after_refresh(self._freeze_gc_after_startup)
        # And draw the header for the start screen (Dashboard has no spec, so the
        # second row stays hidden until a module that describes one is opened).
        self._refresh_header()

        # _exit_caller_stack removed — dead code (was always empty, see __init__).

        try:
            await init_project_db(self._cfg.db_path)
            _startup_mark("project db ready")
        except Exception:
            # Without a schema no module can open a project: the app starts, but
            # everything that writes to the DB will fail with its own errors.
            logger.exception("DB init failed")

        if self._proxy_engine == "daemon":
            # Isolated: ProxyClient facade over the daemon subprocess. Events
            # come back over the event socket and are re-emitted into the TUI
            # EventBus by the client's reader thread, so downstream subscribers
            # (ProxyService → HttpStorage, ProxyScreen) behave as before.
            self._proxy = ProxyClient(
                host=self._cfg.proxy_host,
                port=self._cfg.proxy_port,
                cert_dir=self._cfg.cert_dir,
                db_path=self._cfg.db_path,
            )
        else:
            # Legacy fallback: in-process ProxyServer on a daemon thread.
            # Built through the API layer, which is the only layer allowed to
            # import `modules.proxy` — and which imports it lazily, because it
            # pulls aiohttp and `pentool.utils.cert` (cryptography) into the
            # process while the default daemon engine needs neither.
            self._proxy = self._proxy_api.create_proxy(
                host=self._cfg.proxy_host,
                port=self._cfg.proxy_port,
                cert_dir=self._cfg.cert_dir,
                db_path=self._cfg.db_path,
            )
        # Startup prefs. For ProxyClient these property setters only cache the
        # value while no socket exists; start() pushes them into the daemon.
        self._proxy.intercept_enabled = self._cfg.intercept_enabled
        # Sync scope from config into Proxy
        if self._cfg.scope:
            self._proxy.scope = list(self._cfg.scope)
            logger.info("APP: scope loaded from config: %s", self._cfg.scope)

        # Inject Proxy into the API layer
        self._proxy_api.set_proxy(self._proxy)

        # The service already reached ProxyScreen through its constructor;
        # only storage still has to be opened. Run init_storage synchronously
        # and WAIT for it to complete before auto-opening the last project
        # (which calls switch_db).
        try:
            await self._proxy_service.init_storage()
            _startup_mark("proxy storage ready")
            logger.info("APP: ProxyService init_storage completed")
        except Exception:
            # The proxy storage did not open: request history is not recorded and
            # the Proxy screen shows emptiness while traffic is live.
            logger.exception("ProxyService.init_storage failed")

        # The current project's custom request header is read from its DB and
        # pushed to the proxy process before the user can start sending anything.
        await self.load_custom_header()
        # Same for the project's per-host request limit: Scanner/Intruder/Recon
        # read it from the process-wide limiter before each target request.
        await self.load_host_limit()

        # Initialize global Event Bus and subscribe app-level handlers
        bus = get_event_bus()
        bus.subscribe(FindingDiscovered, self._on_bus_finding_discovered)
        bus.subscribe(ScanStarted, self._on_bus_scan_started)
        bus.subscribe(ScanFinished, self._on_bus_scan_finished)
        bus.subscribe(ScanProgressEvent, self._on_bus_scan_progress)
        bus.subscribe(PassiveScanToggled, self._on_bus_passive_toggled)
        # Sprint 3: subscribe to proxy events via EventBus
        # (proxy emits from its own thread, we bridge via call_from_thread)
        bus.subscribe(ProxyRequestCaptured, self._on_bus_proxy_captured)
        bus.subscribe(ProxyRequestCompleted, self._on_bus_proxy_completed)
        # Recon finds an endpoint → the Target tree shows it (badge + filter) and the
        # Dashboard feed reports it. The site map row is written by the publisher, so
        # this only tells the UI: a headless run has no app and stays silent.
        bus.subscribe(ReconDiscovered, self._on_bus_recon_discovered)
        logger.info("APP: EventBus subscribed")

        self._update_status()
        logger.info("Pentool TUI started")

        # Pre-generate CA certificate in background — so that by the time
        # "Start Proxy" is pressed it is already ready and doesn't slow startup (option C)
        self.run_worker(self._prewarm_ca(), exclusive=False, thread=False)
        self.call_after_refresh(lambda: _startup_mark("first paint"))
        _startup_mark("on_mount end (workers scheduled)")

        _release_pyarrow_thread()

        from pentool.utils.terminal_check import get_terminal_warning

        warning = get_terminal_warning()
        if warning:
            self.notify(warning, severity="warning", timeout=6)

        self.apply_terminal_opacity_on_start()

        # Handle SIGTERM — graceful shutdown on kill/systemd stop (10.2)
        self._setup_signal_handlers()

        # R-16: subscribe to config changes — SettingsScreen will notify us
        # NOTE: do NOT name this _on_config_changed — Textual treats any method
        # matching _(on_)<MessageClass> as a message handler and calls it with the
        # Message object instead of dict, causing an infinite post_message loop.
        self._cfg.add_observer(self._cfg_observer_cb)

        # Apply saved theme
        saved_theme = getattr(self._cfg, "theme", "textual-dark")
        try:
            self.theme = saved_theme
        except InvalidThemeError as exc:
            # The theme from config is a user choice, and if it stopped existing
            # (renamed in a newer Textual) the app stays on the default dark one.
            # Without a log entry this is indistinguishable from "the setting was
            # not saved". Exactly `InvalidThemeError` is caught, the error Textual
            # raises for an unregistered name.
            logger.debug("saved theme %r not applied: %s", saved_theme, exc)

        # Auto-save (Block 3.3) — start if enabled in config
        self._setup_auto_save()

        # Lock Scanner tab if no valid license with scanner_pro feature
        self._refresh_tab_locks()

        # Seed target URL(s) passed via `pentool --url ...` — a NEW project for
        # the target is created, proxy on, target populated, ready to audit.
        # When --url is given we do NOT auto-open the last project.
        pending = getattr(self, "_pending_start_urls", None)
        if pending:
            self.run_worker(self._seed_pending_urls(list(pending)), exclusive=False, thread=False)
        elif getattr(self, "_pending_open_last", False):
            # --last flag: auto-open the most recent project
            self.run_worker(self._auto_open_last_project(), exclusive=False, thread=False)
        # else: no --last, no --url — start with empty project

        # Check for updates in background (if enabled in settings)
        if getattr(self._cfg, "check_updates", True):
            self.run_worker(self._check_for_updates(), exclusive=False, thread=False)

        # Check for a newer PRO build in background (if a PRO license is
        # active) — closes the gap where pentool-pro ships a fix but an
        # already-activated machine keeps running the stale code forever,
        # since the PRO package otherwise only downloads once, at activation.
        self.run_worker(self._check_for_pro_update(), exclusive=False, thread=False)

        # Global AI: if the master switch was left ON (persisted), bring up the
        # MCP server and make AI controls visible right away. If OFF, hide them.
        self._start_ai_if_enabled()

        # -- DEV-ONLY (promo screencasts) ------------------------------
        # Mini-server with widget coordinates for precise xdotool clicks while
        # recording video. Hooked up STRICTLY optionally and never breaks a
        # release: needed only when PENTOOL_COORDS_FILE=<abs.path> (gitignored
        # tools/dev/coords_server.py) AND PENTOOL_COORDS_PORT are set. In normal
        # development/release the env vars are absent — so this is a quiet return.
        try:
            import importlib.util
            import os as _os

            _cspath = _os.environ.get("PENTOOL_COORDS_FILE")
            if _cspath and _os.path.exists(_cspath):
                _spec = importlib.util.spec_from_file_location("_dev_coords_server", _cspath)
                if _spec and _spec.loader:
                    _mod = importlib.util.module_from_spec(_spec)
                    _spec.loader.exec_module(_mod)
                    _mod.activate_coords_worker(self)
        except Exception as exc:  # also log to /tmp (recording diagnostics)
            # The broad `except` here is justified and named deliberately: an
            # arbitrary external file is executed (`exec_module`), and it can fail
            # with anything. The error goes to both the app log and /tmp — the
            # latter is for the recording script, which reads the file past the log.
            logger.exception("coords activation failed: %s", exc)
            try:
                import traceback as _tb

                # Deliberate exception to "file I/O never runs on the UI thread": this is a
                # dev-only diagnostic on a one-shot failure path (a recording script reads
                # the file), not a handler that runs on user data.
                with open("/tmp/pentool_coords_err.log", "a") as _f:
                    _f.write(f"PENTOOL coords activation error: {exc!r}\n")
                    _tb.print_exc(file=_f)
            except OSError as log_exc:
                # Already in the "failed to record the error" branch: the only thing
                # left is not to bring the app down because of diagnostics.
                logger.debug("coords activation error not recorded: %s", log_exc)

    async def _auto_open_last_project(self) -> None:
        """Open the last project from recent_projects at startup."""
        await asyncio.sleep(0.2)  # give Textual time to render the UI
        recent = getattr(self._cfg, "recent_projects", [])
        if not recent:
            return
        path = recent[0]
        if not os.path.exists(path):
            logger.info("APP: last project not found: %s", path)
            return
        logger.info("APP: auto-opening last project: %s", path)
        # Use the same exclusive worker path as manual open — no races
        self._pm.switch_project_db(path, is_new=False)

    async def _store_pending_history_rows(self, urls: list[str]) -> list[int]:
        """Put a "fetch started" row into Proxy history so the history is not empty.

        Returns the row ids, so the result can be written into the same rows afterwards.
        A failure here must not stop the fetch: the rows are a convenience, not the goal.
        """
        if self._proxy_service is None:
            return []
        from datetime import datetime
        from uuid import uuid4

        from pentool.utils.intercepted_request import InterceptedRequest
        from pentool.utils.urls import normalize_url

        rows: list[int] = []
        for url in urls:
            try:
                entry = InterceptedRequest(
                    id=f"pending-{uuid4().hex[:8]}",
                    method="GET",
                    url=normalize_url(url),
                    headers={},
                    body="",
                    timestamp=datetime.now(),
                    state="forwarded",
                    response=None,
                )
                row_id = await self._proxy_service.store_request(entry)
                if row_id is not None:
                    rows.append(row_id)
            except Exception:
                logger.warning("seed: pending history row not stored for %s", url, exc_info=True)
        return rows

    async def _finalize_pending_history_rows(self, rows: list[int]) -> None:
        """Drop the placeholder rows that kept the history non-empty during the fetch.

        They were never requests: the real captured traffic lands as its own rows. Writing a
        status message into their *comment* field (the old behaviour) also lit the 💬 marker on
        a request the user never commented on — "a comment appeared out of nowhere".
        """
        if self._proxy_service is None or not rows:
            return
        for row_id in rows:
            try:
                await self._proxy_service.delete_request(row_id)
            except Exception:
                logger.debug("seed: placeholder row %s not removed", row_id, exc_info=True)

    async def _seed_pending_urls(self, urls: list[str]) -> None:
        """Seed targets from --url flag into Target/SiteMap."""
        await asyncio.sleep(0.6)  # let the TUI render first

        # Create a NEW project for this target (do not reuse the last project).
        # Awaited on purpose: everything below (proxy start, Lightpanda fetch)
        # captures traffic into whatever DB is open at that moment. Fired and
        # forgotten, the switch landed *after* the fetch, so the requests were
        # written into the previously open DB and the new project's history
        # stayed empty — "with --url I don't see any request in the history".
        try:
            new_path = self._project_path_for_target(urls[0])
            await self._pm.switch_project_db_awaited(new_path, is_new=True)
        except Exception:
            # No project — no capture: an empty start with a reason in the log
            # is better than the target's traffic landing in another project's
            # history, which is what the racing switch used to produce.
            logger.exception("seed: new project create failed — seed aborted")
            return

        # The seed writes into Target (the URL itself and, right below, the
        # host's scope), so the screen has to exist even though the user has not
        # opened it: with lazy screens it is not in the DOM until asked for.
        try:
            await self.ensure_module_screen("target")
        except Exception:
            # Without Target the seed still gives a running proxy and a project;
            # say so instead of dropping the flag's effect silently.
            logger.exception("seed: Target screen not mounted")

        for url in urls:
            try:
                from pentool.utils.parser import ParsedRequest
                from pentool.utils.urls import normalize_url

                # Target gets the same interpretation of the target as the fetch does: a
                # scheme-less `host:port` used to land in the tree as an unparseable URL.
                self.post_message(SendUrlToTarget(ParsedRequest(method="GET", url=normalize_url(url))))
            except Exception:
                # The host from --url never landed in Target: the flag fired but the
                # target is not in the tree — so a traceback is needed, not a line.
                logger.exception("seed: url %s not seeded", url)

        real = bool(getattr(self, "_pending_start_browser", False))
        # `--no-browser` (or the missing-browser fallback, which the CLI reports as
        # `_pending_start_browser = False`): one plain HTTP request through the proxy.
        # `real` stays False, so the browser fetch is skipped — but the request must
        # still happen, or the seeded project opens with an empty HTTP History.
        plain_http = bool(getattr(self, "_pending_start_plain_http", False)) or not real
        use_ai = bool(getattr(self, "_pending_start_ai", False))

        # If --ai flag was passed, start the MCP server and enable AI
        if use_ai:
            try:
                from pentool.services.ai.factory import start_ai

                self.run_worker(start_ai(self._cfg, _force=True))
                logger.info("seed: --ai: starting MCP server")
            except Exception:
                # --ai did not start: the AI panel stays inactive even though the
                # flag was passed — only a traceback shows the reason.
                logger.exception("seed: --ai start failed")
            try:
                from pentool.core.config import get_config

                cfg = get_config()
                cfg.ai_enabled = True
            except Exception:
                # The --ai flag only stays on in config: if writing it failed, the
                # next launch will already be without AI, and without a log entry
                # there is no way to guess that.
                logger.exception("seed: --ai flag not persisted")

        # Start the proxy so --real traffic (and subsequent manual use) can be
        # intercepted and land in the project.
        proxy_started = False
        try:
            if not (self._proxy and self._proxy.is_running):
                self._start_proxy(notify=False)  # automatic start: no toast
                proxy_started = True
        except Exception:
            # The proxy did not come up — with --real traffic will not go through
            # it at all, so the project stays empty with no visible reason.
            logger.exception("seed: proxy start failed")

        logger.info(
            "seed: --url(browser)=%s proxy_started=%s proxy_running=%s",
            real,
            proxy_started,
            bool(self._proxy and self._proxy.is_running),
        )
        # Auto-scope: the host is added to scope ALWAYS with --real, even if the
        # fetch failed. Without this the host lands in neither SiteMap.scope nor
        # ProxyServer.scope, and tech detection does not run.
        for target_url in urls:
            try:
                from urllib.parse import urlparse

                from pentool.tui.mixins.auto_scope import _force_scope_host

                parsed = urlparse(target_url)
                host = parsed.netloc or parsed.hostname or target_url
                logger.info("seed: force-scope %s (real=%s)", host, real)
                _force_scope_host(host, self)
            except Exception:
                # The host did not get into scope: requests to it land in Proxy
                # history as out-of-scope, and tech detection does not run at all.
                logger.exception("seed: force-scope failed for %s", target_url)

        if real or plain_http:
            # A row per target right away: the browser takes ~1 s to start, and an empty
            # history in that window reads as "nothing works".
            pending_rows = await self._store_pending_history_rows(urls)
            try:
                if real:
                    # Actually fetch the target(s) through the proxy so real requests
                    # show up in the project (not just a dry seed entry).
                    logger.info("--url: calling _do_real_fetch for %s", urls)
                    # Run the WHOLE browser fetch in an executor thread (time.sleep,
                    # subprocess.run) — Textual's loop doesn't pump `await
                    # asyncio.sleep()` inside this worker, which hung the old async
                    # wait-loop and produced zero logs/children.
                    loop = asyncio.get_running_loop()
                    ok = await asyncio.wait_for(
                        loop.run_in_executor(None, self._do_browser_fetch_sync, urls), timeout=140
                    )
                    logger.info("--url: fetch done ok=%s", ok)
                    if ok:
                        self.call_after_refresh(self._refresh_target_tree)
                    else:
                        self.notify(
                            "--url: browser fetch didn't capture traffic",
                            severity="warning",
                            timeout=6,
                        )
                else:
                    # --no-browser (or the missing-browser fallback): one plain HTTP
                    # request per target through the proxy, no JS. `real` is False here,
                    # so this is the only path that produces the promised request.
                    proxy_host = (self._proxy.host if self._proxy else None) or "127.0.0.1"
                    proxy_port = (self._proxy.port if self._proxy else None) or 8080
                    proxy_url = f"http://{proxy_host}:{proxy_port}"
                    ca_path = os.path.join(self._cfg.cert_dir, "ca.crt")
                    logger.info("--url: --no-browser: plain HTTP fetch for %s via %s", urls, proxy_url)
                    # Blocking urllib I/O: executor thread, so the TUI keeps painting.
                    loop = asyncio.get_running_loop()
                    ok = await loop.run_in_executor(None, self._do_http_fallback_fetch, urls, proxy_url, ca_path)
                    logger.info("--url: plain HTTP fetch done ok=%s", ok)
                    if ok:
                        self.call_after_refresh(self._refresh_target_tree)
                    else:
                        self.notify(
                            "--url: plain HTTP request didn't capture traffic",
                            severity="warning",
                            timeout=6,
                        )
            except Exception as exc:
                from pentool.core.error_guard import err

                err(exc, "--url browser fetch failed", self, severity="warning")
            finally:
                await self._finalize_pending_history_rows(pending_rows)

        proxy_ready = proxy_started or bool(self._proxy and self._proxy.is_running)
        ready = "proxy on, ready to audit" if proxy_ready else "ready to audit"
        self.notify(f"New project for {len(urls)} URL(s) — {ready}.", timeout=6)

    def _do_browser_fetch_sync(self, urls: list[str]) -> bool:
        """Fetch URLs through proxy via headless Chrome in executor thread (avoids asyncio hang)."""
        import subprocess
        import time

        # The proxy starts async via _start_proxy — wait up to ~10s (time.sleep).
        waited = 0
        while not (self._proxy and self._proxy.is_running):
            time.sleep(0.2)
            waited += 0.2
            if waited >= 10:
                break
        if not (self._proxy and self._proxy.is_running):
            logger.info("--url: proxy not ready after %.1fs, cannot fetch", waited)
            return False

        proxy_host = self._proxy.host or "127.0.0.1"
        proxy_port = self._proxy.port or 8080
        proxy_url = f"http://{proxy_host}:{proxy_port}"

        # Lightpanda binary (third-party, not a pip dep) drives --real now. It
        # executes JS and, with --http-proxy + --ca-cert, sends the real request
        # through OUR MITM proxy so it lands in HTTP History + Target (same as
        # the old Chromium/Playwright path, without the Node/browser stack).
        import pentool.utils.lightpanda as _lp

        # Trust our MITM CA so HTTPS captures work (not just HTTP).
        ca_path = os.path.join(self._cfg.cert_dir, "ca.crt")

        binary = _lp.find_lightpanda_binary()
        if binary is None:
            # Lightpanda is a third-party binary and may be missing from an
            # install. Without it `--url` used to do nothing at all:
            # the project was created, the proxy came up, but history stayed
            # empty — it looked like "interception is broken". Now we fall back to
            # a plain HTTP request through our proxy: no JS runs, but the request
            # lands in history and in the Target tree.
            logger.warning("--url: lightpanda не найден — перехожу на HTTP-фолбэк (без JS)")
            return self._do_http_fallback_fetch(urls, proxy_url, ca_path)

        from pentool.utils.urls import normalize_url

        # A scheme-less `host:port` made Lightpanda fetch something else entirely (the run
        # produced one odd POST and an empty history) — normalise before asking for it.
        cmd = [binary, "fetch"]
        cmd.extend(normalize_url(url) for url in urls)
        cmd += [
            "--dump",
            "html",
            "--http-proxy",
            proxy_url,
            # 3000 ms of extra waiting delayed the first captured request by ~3 s on top of
            # the process start; the page is usable much earlier.
            "--wait-ms",
            "800",
            *lightpanda_args(),
        ]
        if os.path.isfile(ca_path):
            cmd += ["--ca-cert", ca_path]

        logger.info("--url: running lightpanda fetch via subprocess in executor (bin=%s)", binary)
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120,
            )
            logger.info("--url: lightpanda returned rc=%s", result.returncode)
            out = (result.stdout or "").strip()
            err = (result.stderr or "").strip()
            for line in err.splitlines():
                logger.debug("--url: %s", line)
            if result.returncode != 0:
                logger.warning(
                    "--url: lightpanda exited %s: %s",
                    result.returncode,
                    (err.splitlines()[-1] if err else ""),
                )
                return False
            return bool(out)
        except subprocess.TimeoutExpired:
            logger.warning("--url: lightpanda timed out")
            return False
        except Exception as exc:
            logger.warning("--url: lightpanda capture error: %s", exc)
            return False

    def _do_http_fallback_fetch(self, urls: list[str], proxy_url: str, ca_path: str) -> bool:
        """Fetch a URL with a plain HTTP request through our proxy (no browser).

        Needed when Lightpanda is not installed: without it `--real` created not a
        single request, and interception looked broken. We trust our own CA so
        that HTTPS lands in history too.
        """
        import ssl
        import urllib.error
        import urllib.request

        context = (
            ssl.create_default_context(cafile=ca_path) if os.path.isfile(ca_path) else ssl.create_default_context()
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}),
            urllib.request.HTTPSHandler(context=context),
        )
        opener.addheaders = [
            ("User-Agent", f"pentool/{__version__} (real-fetch fallback)"),
            *get_headers().items(),
        ]

        from pentool.utils.urls import normalize_url

        captured = 0
        for url in (normalize_url(u) for u in urls):
            try:
                with opener.open(url, timeout=25) as response:
                    response.read(64 * 1024)
                captured += 1
                logger.info("--url: HTTP-фолбэк забрал %s (status=%s)", url, response.status)
            except Exception:
                # Timeout/proxy refusal/certificate — one reason per URL.
                logger.warning("--url: HTTP-фолбэк не смог забрать %s", url, exc_info=True)
        return captured > 0

    def _refresh_target_tree(self) -> None:
        try:
            target = self.require_module_screen("target")
            target._refresh_tree()
        except Exception as exc:
            # The Target screen is built lazily: during a --url run it may not exist
            # yet, and that is normal. Telling the norm from "the tree was not
            # refreshed" is only possible through the log entry.
            logger.debug("--url: Target tree not refreshed: %s", exc)

    def _project_path_for_target(self, url: str) -> str:
        """Build a clean .db path for a target URL with a date+time stamp so each
        `pentool --url ...` run creates a fresh, uniquely-named project.

        e.g. ~/.config/pentool/projects/xss-game.appspot.com_20260818_185030.db
        """
        from urllib.parse import urlparse

        host = urlparse(url if "://" in url else f"//{url}").netloc or url
        host_clean = "".join(c if (c.isalnum() or c in "._-") else "_" for c in host).strip(".")
        if not host_clean:
            host_clean = "target"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # The projects dir comes from the config, not from `db_path`: `db_path` points at
        # the project that is open now, so deriving from it nested projects/projects/...
        # deeper on every run. With `--config` the dir lives next to that file (T-024).
        projects_dir = Path(self._cfg.projects_dir)
        projects_dir.mkdir(parents=True, exist_ok=True)
        return str(projects_dir / f"{host_clean}_{stamp}.db")

    async def _check_for_updates(self) -> None:
        """Check for a new version in the background. Show notify if an update is available."""
        import asyncio as _asyncio

        await _asyncio.sleep(3.0)  # give the UI time to fully load
        try:
            from pentool.core.updater import check_update_async

            info = await check_update_async()
            if info.has_update:
                self.notify(
                    f"New version available: {info.latest_version} — run `pentool update`",
                    severity="information",
                    timeout=10,
                )
                logger.info("APP: update available: %s", info.latest_version)
        except Exception as exc:
            logger.debug("APP: update check failed: %s", exc)

    async def _check_for_pro_update(self) -> None:
        """Re-download PRO package if newer build published (no-op if no PRO)."""
        import asyncio as _asyncio

        await _asyncio.sleep(4.0)  # after the pip-update check, UI settled
        try:
            from pentool.core.license import check_and_update_pro_package

            result = await check_and_update_pro_package()
            if result.updated:
                self.notify(
                    "PRO package updated to the latest build — restart Pentool to use it.",
                    severity="information",
                    timeout=10,
                )
                logger.info("APP: PRO package updated to a newer build")
            elif result.warning:
                self.notify(result.warning, severity="warning", timeout=15)
                logger.warning("APP: PRO package incompatible: %s", result.warning)
        except Exception as exc:
            logger.debug("APP: PRO update check failed: %s", exc)

    def _cfg_observer_cb(self, changed_fields: dict) -> None:
        """Config Observer callback (named to avoid Textual _on_* dispatch collision)."""
        self.post_message(ConfigChanged(changed_fields))

    #: Below this terminal width the layout switches to its compact form.
    #:
    #: 100, not 80: the Proxy history filter bar needs 98 cells inside the card
    #: (five labelled fields plus two spelled-out toggles and Filter/Clear), and
    #: the window frame takes four of them. At exactly 100 columns the bar was
    #: clipped — measured on the real screen, not in a synthetic host. The frame
    #: margin also drops to zero in the narrow form, and the 25% inspector is
    #: hidden, which is what a 100-column terminal wants anyway.
    NARROW_BREAKPOINT: int = 100

    #: How long a dying app waits for the crash report before giving up on the
    #: network and writing the traceback locally instead. Bounded on purpose: the
    #: terminal must not stay frozen while a crash is uploaded.
    _CRASH_REPORT_JOIN_TIMEOUT: float = 3.0

    def on_resize(self, event) -> None:
        """Adapt the layout to the terminal width — never the user's state.

        This used to call ``ProxyScreen.action_toggle_inspector()`` when the
        terminal dropped below 80 columns. That flipped ``_inspector_visible``,
        so widening the terminal again did *not* bring the inspector back: a
        layout reaction had permanently changed a user preference (F-027,
        ADR-7).

        Now the width only sets a class on the base screen. CSS decides what a
        narrow terminal shows, and the user's own choice survives the trip
        down to 60 columns and back.

        The class goes on ``screen_stack[0]`` rather than ``self.screen``: the
        latter is the top of the stack, so an open dialog would take the class
        with it and the module underneath would stay unmarked until the next
        resize.
        """
        try:
            stack = self.screen_stack
            stack[0].set_class(event.size.width < self.NARROW_BREAKPOINT, "narrow")
        except IndexError:  # pragma: no cover - screen missing during teardown
            # The screen stack is empty only while the app is being torn down; the
            # `narrow` class is of no use to anyone then. `IndexError` is caught,
            # not `Exception`, so a typo in `set_class` stays visible.
            logger.debug("on_resize: no screen to mark narrow")

    @on(ModuleSelected)
    def on_module_selected(self, event: ModuleSelected) -> None:
        self._switch_to(event.module_id)

    def action_switch_module(self, module_id: str) -> None:
        self._switch_to(module_id)
        try:
            self.query_one(ModuleTabs).select_module(module_id)
        except NoMatches as exc:
            # The screen is already switched by the line above; a refusal here means
            # the tab highlight diverged from the content — visible to the eye, but
            # only the log entry shows the reason.
            logger.debug("switch_module: tab highlight not updated: %s", exc)

    def on_key(self, event) -> None:
        """Ctrl+A select-all, Ctrl+E export, F2-F4 module tabs."""
        import time as _time_mod

        key = event.key

        # ── Ctrl+A: select all text in focused TextArea or Input ──────────────
        if key == "ctrl+a":
            focused = self.focused
            if focused is not None:
                if hasattr(focused, "select_all"):
                    focused.select_all()
                    event.prevent_default()
                    return
                # TextArea.action_select_all exists in Textual ≥ 0.47
                if hasattr(focused, "action_select_all"):
                    focused.action_select_all()
                    event.prevent_default()
                    return

        now = _time_mod.monotonic()

        # Reset state on timeout
        if self._key_seq_state and (now - self._key_seq_time) > self._key_seq_timeout:
            self._key_seq_state = ""

        if self._key_seq_state == "P":
            # Second character of the sequence
            self._key_seq_state = ""
            if key == "h":
                self.action_proxy_tab("http")
                event.prevent_default()
                return
            elif key == "i":
                self.action_proxy_tab("intercept")
                event.prevent_default()
                return
            elif key == "w":
                self.action_proxy_tab("ws")
                event.prevent_default()
                return
        elif key == "P":
            # Start of Shift+P sequence (P already does switch_module, we'll catch the second key)
            self._key_seq_state = "P"
            self._key_seq_time = now
            # No preventDefault — Binding with "P" will fire first (switch to proxy),
            # then if the user presses h/i/w — it will switch to the sub-tab

    async def action_proxy_tab(self, tab: str) -> None:
        self.action_switch_module("proxy")
        tab_ids = {
            "http": "tab-http-history",
            "intercept": "tab-intercept",
            "ws": "tab-ws-history",
        }
        tab_id = tab_ids.get(tab)
        if not tab_id:
            return
        try:
            # Get-or-mount: the hotkey may be the first thing the user presses,
            # so the Proxy screen can legitimately not exist yet.
            proxy_screen = await self.ensure_module_screen("proxy")
            if proxy_screen is None:
                logger.debug("proxy_tab %s: proxy screen unavailable", tab_id)
                return
            from textual.widgets import TabbedContent

            tabs = proxy_screen.query_one("#proxy-subtabs", TabbedContent)
            tabs.active = tab_id
            self.call_after_refresh(lambda tid=tab_id: self._focus_proxy_table(proxy_screen, tid))
        except NoMatches as exc:
            # The user pressed a tab hotkey — and stayed on the old tab. The tab
            # panel is not mounted yet; there are no other reasons here.
            logger.debug("proxy_tab %s: switch failed: %s", tab_id, exc)

    async def action_utils_tab(self, kind: str) -> None:
        """Open Utils on one of its sub-tabs (D / C / Q hotkeys).

        The three tools merged into one module, so the old keys now switch the
        module *and* the sub-tab — one keystroke still lands on the tool.
        """
        self.action_switch_module("utils")
        try:
            # Get-or-mount: the hotkey may be the first thing the user presses.
            utils_screen = await self.ensure_module_screen("utils")
            if utils_screen is None:
                logger.debug("utils_tab %s: utils screen unavailable", kind)
                return
            utils_screen.select_subtab(kind)  # type: ignore[attr-defined]
        except NoMatches as exc:
            # The sub-tab strip is not mounted yet — the module switch still
            # happened, so the user is on Utils, just on its first sub-tab.
            logger.debug("utils_tab %s: switch failed: %s", kind, exc)

    def _focus_proxy_table(self, proxy_screen: object, tab_id: str) -> None:
        """Focus the DataTable in the specified Proxy tab."""
        try:
            from textual_fastdatatable import DataTable

            table_ids = {
                "tab-http-history": "#request-list",
                "tab-intercept": None,  # intercept has no table
                "tab-ws-history": "#ws-request-list",
            }
            table_sel = table_ids.get(tab_id)
            if table_sel:
                table = proxy_screen.query_one(table_sel, DataTable)  # type: ignore[union-attr]
                table.focus()
                if table.row_count > 0:
                    table.move_cursor(row=0)
        except (NoMatches, ImportError) as exc:
            # Focus is not worth crashing over, but "switched to a tab while the
            # keyboard stayed on the old one" is otherwise undiagnosable.
            # Two expected causes are named: the table is not in the tree
            # (`NoMatches`) and `textual_fastdatatable` itself is missing (`ImportError`).
            logger.debug("_focus_proxy_table %s: %s", tab_id, exc)

    def _focus_repeater_editor(self, repeater) -> None:
        """Set focus to the RequestEditor in the active Repeater tab."""
        try:
            from pentool.tui.widgets.request_editor import RequestEditor

            tab_id = repeater._active_tab_id
            if tab_id:
                editor = repeater.query_one(f"#req-editor-{tab_id}", RequestEditor)
                # The TextArea is ContentPanel's #cp-body-widget; focusing a
                # made-up "#editor-area" raised NoMatches into the except below.
                editor.content_widget.focus()
        except NoMatches as exc:
            # The comment above is exactly about this except: it once hid a typo in
            # the selector. That is why exactly `NoMatches` is caught — "there is no
            # editor in the tree" — while `AttributeError` from a wrong object is
            # left to bubble up: that is a typo, and typos must be seen.
            logger.debug("_focus_repeater_editor: %s", exc)

    def action_repeater_send(self) -> None:
        """Ctrl+Space / ctrl-at — send the request to Repeater regardless of focus depth."""
        if self._active_module != "repeater":
            return
        try:
            repeater = self.require_module_screen("repeater")
            repeater.action_send()
        except NoMatches as exc:
            # The Repeater screen is not in the tree — the active module and the DOM
            # diverged (the switch has not landed yet). The hotkey will not work.
            logger.debug("repeater_send: screen not mounted: %s", exc)
        except Exception:
            # Ctrl+Space silently doing nothing is the worst possible hotkey
            # outcome: the user presses it again and again. Anything that is not
            # `NoMatches` here is a failure inside sending, and a traceback is needed.
            logger.exception("repeater_send: send failed")

    # Modules available without an open project
    _FREE_MODULES = module_catalog.free_ids()

    def _refresh_tab_locks(self) -> None:
        """Grey out the tabs of PRO modules the current licence does not unlock.

        One loop over the catalog: before this, Scanner had its own copy of the check
        and Recon another, so a third PRO module would have needed a third copy.
        """
        pro_modules = [module for module in module_catalog.CATALOG if module.license_feature]
        if not pro_modules:
            return
        try:
            from pentool.core.license import get_session_license

            licence = get_session_license()
            unlocked = {
                module.id: bool(licence.valid and licence.has_feature(module.license_feature)) for module in pro_modules
            }
        except Exception:
            # A licence read error means "we don't know", not "allowed": every PRO tab
            # stays locked and the reason goes to the log with a traceback — otherwise
            # "the licence does not work" cannot be told apart from a broken licence file.
            logger.exception("license check failed, PRO tabs stay locked")
            unlocked = {module.id: False for module in pro_modules}
        try:
            tabs = self.query_one("#module-tabs", ModuleTabs)
        except NoMatches as exc:
            # The locks did not apply — the tabs look available. Without a log entry
            # this looks like "the licence does not work" instead of "no widget".
            logger.debug("tab locks not applied: %s", exc)
            return
        for module_id, allowed in unlocked.items():
            tabs.set_module_locked(module_id, not allowed)

    def _switch_to(self, module_id: str) -> None:
        if module_id == self._active_module and self._screens.is_mounted(module_id):
            # Already here *and* the screen exists. If a previous mount failed
            # (lazy screens mount asynchronously), a repeated click must retry
            # instead of silently doing nothing.
            return
        if get_screen_class(module_id) is None:
            # The screen is not registered — e.g. Recon, which lives in the PRO
            # submodule: without it screen_registry silently skips the entry, and
            # the tab used to open an empty window with no explanation.
            logger.warning("_switch_to: module %r has no screen registered", module_id)
            self.notify(
                f"Модуль «{module_id}» недоступен: его экран не найден в этой сборке "
                "(PRO-подмодуль не установлен или устарел).",
                severity="warning",
                timeout=6,
            )
            return
        if not self._project_loaded and not self._skip_project_guard and module_id not in self._FREE_MODULES:
            self.notify(
                "Please create or open a project first (Ctrl+N / Ctrl+O)",
                severity="warning",
                timeout=4,
            )
            return
        # PRO modules: the feature each one needs is declared once, in the catalog.
        feature = module_catalog.license_feature(module_id)
        if feature:
            try:
                from pentool.core.license import get_session_license

                licence = get_session_license()
                allowed = bool(licence.valid and licence.has_feature(feature))
            except Exception:
                # There used to be a `pass` here, and any licence read failure opened
                # the paid screen — the error worked for the user, not against them.
                # Now an unverifiable licence denies access and logs a traceback.
                logger.warning("license check failed for %r, access denied", module_id, exc_info=True)
                self.notify(
                    f"🔒 {module_catalog.label(module_id)} — could not verify the license. "
                    "Open Settings → License and activate the key again.",
                    severity="warning",
                    timeout=6,
                )
                return
            if not allowed:
                # The key can be valid and still lack the feature (a plan without
                # ai_discovery, for instance) — say so instead of "no access".
                self.notify(
                    f"🔒 {module_catalog.label(module_id)} — paid feature. Activate a key in Settings → License.",
                    severity="warning",
                    timeout=5,
                )
                return
        self._active_module = module_id
        self._after_module_switch(module_id)
        if self._screens.is_mounted(module_id):
            # Coming back to a screen that is already in the DOM: instant, no
            # mount and no reload — that is what makes repeated switches cheap.
            self._screens.show(module_id)
            return
        # First visit to this module: build it off the message loop and show it
        # when it is ready. The guards above already told the user something is
        # happening (hint bar / labels are updated by _after_module_switch).
        self.run_worker(
            self._activate_module(module_id),
            group="screen-mount",
            exclusive=True,
            thread=False,
        )

    def _settle_layout(self, screen: Any) -> None:
        """Mark a screen mounted hidden for a fresh layout pass, and nudge its tables.

        A screen is mounted with `display = False` on purpose (a visible mount paints
        over the current screen for a frame), and Textual lays such a subtree out with
        zero sizes. When the switcher reveals it, not every child re-runs its layout:
        the fast data table keeps its stale dimensions and paints only part of it —
        "the first visit to Proxy history leaves half the screen, switching away and back
        fixes it". The Intruder body mounts its panes a few frames later, which is the
        same symptom with a bigger area.

        This method only *marks* the subtree for re-layout: it must run in the same
        tick the screen is shown, because the compositor refresh that follows performs
        the layout before painting — that is what makes the first visible frame whole.
        The fast data table's dimension flag is set only when the widget already has a
        real size; at 0×0 it would be consumed by a layout that cannot paint anything.
        """
        try:
            screen.refresh(layout=True)
            with_size = self._layout_settled(screen)
            for child in screen.query("*"):
                if with_size and hasattr(child, "_require_update_dimensions"):
                    child._require_update_dimensions = True
                if hasattr(child, "refresh"):
                    child.refresh(layout=True)
        except Exception:
            # A partially painted screen is the symptom this prevents; the reason has to
            # stay in the log so the next "half a screen" report is diagnosable.
            logger.debug("screens: layout settle failed for %s", module_id_hint(screen), exc_info=True)

    @staticmethod
    def _layout_settled(screen: Any) -> bool:
        """True once the screen and every displayed direct child have a real size."""
        region = getattr(screen, "region", None)
        if region is None:
            return True  # fake screens in unit tests have no Textual geometry
        if region.width <= 0 or region.height <= 0:
            return False
        children = getattr(screen, "children", ())
        for child in children:
            if not getattr(child, "display", True):
                continue
            child_region = getattr(child, "region", None)
            if child_region is None:
                continue
            if child_region.width <= 0 or child_region.height <= 0:
                return False
        return True

    async def _activate_module(self, module_id: str) -> None:
        """Mount, show and lay out a module screen as **one** visible frame.

        A screen is mounted hidden and revealed by the switcher; its subtree has
        zero-size geometry until Textual runs several layout passes (screen →
        container → pane → body). Those passes are asynchronous (Resize/Layout
        messages, then the screen update timer), so without help the first
        painted frame is half-built — and because Textual paints by diff, the
        terminal keeps the previous screen's cells in the part that was not
        painted yet ("a piece of the Dashboard stays under Proxy").

        A batch holds the terminal paint back while the passes are driven
        explicitly: the first frame the user sees is the settled screen, with a
        single full repaint that also clears the old screen's cells.

        `_after_module_switch` already ran when the switch started, but the screen
        did not exist yet then — anything it does *to the screen* (Proxy's labels,
        for instance) was skipped. Repeat it once the widget is there.
        """
        with self.batch_update():
            screen = await self._screens.activate(module_id)
            if screen is None:
                return
            # Mark the subtree for layout, let Textual cascade the new sizes (the
            # fast tables also get their dimension flag once they have a real
            # size), then settle once more and release the paint.
            self._settle_layout(screen)
            await self._settle_before_paint(screen)
            self._settle_layout(screen)
            await self._settle_before_paint(screen)
            screen.refresh()
        self.call_after_refresh(self._after_module_switch, module_id)

    @staticmethod
    def _geometry_snapshot(screen: Any) -> tuple:
        """Every displayed widget's region — compared between layout passes."""
        region = getattr(screen, "region", None)
        head = (region.x, region.y, region.width, region.height) if region is not None else None
        parts: list[tuple] = []
        for widget in screen.query("*"):
            if not getattr(widget, "display", True):
                continue
            widget_region = getattr(widget, "region", None)
            if widget_region is None:
                continue
            parts.append((id(widget), widget_region.x, widget_region.y, widget_region.width, widget_region.height))
        return head, tuple(parts)

    async def _settle_before_paint(self, screen: Any, *, max_passes: int = 15, min_passes: int = 3) -> None:
        """Run Textual's layout passes until the geometry stops changing.

        Must be called inside `batch_update`: the screen update timer is disabled
        while batching, so `_refresh_layout` is driven explicitly and the
        between-pass awaits let posted Resize/Layout messages be processed. The
        loop is bounded, so a screen that keeps changing can never block a module
        switch for long — it is simply painted at whatever state it reached.
        """
        previous: tuple | None = None
        stable = 0
        for index in range(max_passes):
            await asyncio.sleep(0.005)
            refresh_layout = getattr(self.screen, "_refresh_layout", None)
            if not callable(refresh_layout):
                return
            try:
                refresh_layout()
            except Exception:
                logger.debug("screens: layout pass failed for %s", module_id_hint(screen), exc_info=True)
                return
            snapshot = self._geometry_snapshot(screen)
            if snapshot == previous:
                stable += 1
                if stable >= 2 and index + 1 >= min_passes:
                    return
            else:
                stable = 0
                previous = snapshot

    # ── Bottom hints row: one line, Global/Module switch ──────────────────
    @on(ToolbarButton.Pressed, "#hints-global")
    def _hints_pick_global(self, _: ToolbarButton.Pressed) -> None:
        self._set_hints_scope(SCOPE_GLOBAL)

    @on(ToolbarButton.Pressed, "#hints-module")
    def _hints_pick_module(self, _: ToolbarButton.Pressed) -> None:
        self._set_hints_scope(SCOPE_MODULE)

    def action_hints_toggle_scope(self) -> None:
        """F2: flip between the module keys and the global keys."""
        self._set_hints_scope(SCOPE_GLOBAL if self._hints_scope == SCOPE_MODULE else SCOPE_MODULE)

    def _set_hints_scope(self, scope: str) -> None:
        if scope == self._hints_scope:
            return
        self._hints_scope = scope
        self._render_hints()

    def _render_hints(self) -> None:
        """Draw the one hints row: switch state + keys of the selected scope."""
        try:
            global_btn = self.query_one("#hints-global", ToolbarButton)
            module_btn = self.query_one("#hints-module", ToolbarButton)
            text = self.query_one("#hints-text", Static)
        except NoMatches as exc:
            # Keys would keep describing the previous module — i.e. teach keys
            # this screen does not have. Not fatal, but not worth silence.
            logger.debug("hints row not ready: %s", exc)
            return

        module_btn.label = module_label(self._hints_module)
        global_btn.set_class(self._hints_scope == SCOPE_GLOBAL, "hints-chip-on")
        module_btn.set_class(self._hints_scope == SCOPE_MODULE, "hints-chip-on")

        if self._hints_scope == SCOPE_GLOBAL:
            entries = [entry for entry in registry.get_entries(SCOPE_GLOBAL) if entry.show and entry.description]
            entries.sort(key=lambda entry: (-len(entry.keys), entry.keys))
            markup = " │ ".join(render_global_entry(entry.keys, entry.description) for entry in entries)
        else:
            module_entries = [
                entry
                for group in module_catalog.hints_groups(self._hints_module)
                for entry in registry.get_entries(group)
            ]
            if module_entries:
                markup = build_status_bar_markup(module_entries)
            else:
                # Utils, Extensions, Recon and Settings have no hint group of their own.
                # They used to show an empty "—" row that taught nothing; the global
                # keys are at least true in every module.
                markup = build_status_bar_markup(
                    [entry for entry in registry.get_entries(SCOPE_GLOBAL) if entry.show and entry.description]
                )
        text.update(markup or "[dim]—[/]")

    # ── Module header: row 1 state + row 2 actions/tabs/more ──────────────
    def refresh_header(self) -> None:
        """Public: the active screen asks for its header to be redrawn."""
        self._refresh_header()

    def _header_slots(self) -> tuple | None:
        """Header widget references, looked up once and reused.

        `_refresh_header` runs on every module switch and every start/stop transition
        (2–8 times each) and walked the DOM 19 times per run for widgets that `compose`
        creates once and nothing recreates. The cache is dropped when a lookup fails, so
        a rebuilt header is picked up instead of raising or drawing into dead widgets.
        """
        cached = getattr(self, "_hdr_slots", None)
        if cached is not None:
            return cached
        try:
            slots = (
                [self.query_one(f"#hdr-state-{slot}", ToolbarButton) for slot in (1, 2, 3)],
                [self.query_one(f"#hdr-act-{slot}", ToolbarButton) for slot in range(1, 10)],
                [self.query_one(f"#hdr-tab-{slot}", ToolbarButton) for slot in range(1, 6)],
                self.query_one("#hdr-more", ToolbarButton),
                self.query_one("#hdr-counters", Static),
                self.query_one("#module-header", Horizontal),
            )
        except NoMatches:
            logger.debug("header: slots not mounted yet, redraw skipped")
            self._hdr_slots = None
            return None
        self._hdr_slots = slots
        return slots

    def _refresh_header(self) -> None:
        """Draw the header from the active screen's `HeaderSpec` (or hide it)."""
        screen = self.module_screen(self._active_module)
        provider = screen if isinstance(screen, HeaderProvider) else None
        if provider is None and screen is not None and hasattr(screen, "header_spec"):
            # A screen that *describes* a header but misses one protocol method is silently
            # treated as "no header": every button disappears. That is how Recon lost its
            # Start/Stop — `header_tab_selected` was missing, so it is not a HeaderProvider.
            missing = [
                name for name in ("header_spec", "header_action", "header_tab_selected") if not hasattr(screen, name)
            ]
            logger.warning(
                "header: %s is not a HeaderProvider (missing: %s) — its header buttons are hidden",
                type(screen).__name__,
                ", ".join(missing) or "?",
            )
        spec = provider.header_spec() if provider is not None else None
        self._header_provider = provider

        # The header may be redrawn before its own row exists (module switch during
        # the first frame, a timer tick after the composition was reset). The helper
        # caches the slots after the first successful lookup and answers None when the
        # row is absent: "nothing to draw yet", not a crash.
        slots = self._header_slots()
        if slots is None:
            return
        state_buttons, action_buttons, tab_buttons, more_button, counters, header = slots

        state_items = spec.state if spec else ()
        for button, item in zip(state_buttons, state_items, strict=False):
            button.data_action = item.action
            button.label = item.label
            button.display = True
            # State buttons are ALWAYS clickable (a stopped proxy must be
            # startable from the header); `enabled` only drives the colour.
            # `button.disabled` (not the CSS class) is what gates the click in
            # ToolbarButton.on_click.
            button.disabled = False
            button.set_class(item.enabled, "hdr-state-on")
            button.set_class(not item.enabled, "hdr-state-off")
        for button in state_buttons[len(state_items) :]:
            button.display = False
            button.disabled = True
            button.data_action = ""

        counters.update("  ".join(spec.counters) if spec and spec.counters else "")
        counters.display = bool(spec and spec.counters)

        action_items = spec.actions if spec else ()
        for button, item in zip(action_buttons, action_items, strict=False):
            button.data_action = item.action
            button.label = item.label
            button.display = True
            button.disabled = not item.enabled
        for button in action_buttons[len(action_items) :]:
            button.display = False
            button.disabled = True
            button.data_action = ""

        tab_items = spec.tabs if spec else ()
        for button, item in zip(tab_buttons, tab_items, strict=False):
            button.data_tab = item.id
            button.label = item.label
            button.display = True
            button.disabled = False
            button.set_class(item.id == (spec.active_tab if spec else ""), "hdr-tab-on")
        for button in tab_buttons[len(tab_items) :]:
            button.display = False
            button.disabled = True
            button.data_tab = ""

        has_more = bool(spec and spec.more)
        more_button.display = has_more
        more_button.disabled = not has_more

        # Row 2 is shown when the module has anything to put there: sub-tabs,
        # sub-tab actions, a `⋯` menu — or just state and counters (Dashboard:
        # proxy state + live request rate, no tabs of its own).
        header.display = bool(
            spec and not spec.is_empty() and (spec.tabs or spec.actions or spec.more or spec.state or spec.counters)
        )

    @on(ToolbarButton.Pressed, ".hdr-state")
    def _on_hdr_state(self, event: ToolbarButton.Pressed) -> None:
        self._dispatch_header_action(getattr(event.button, "data_action", ""))

    @on(ToolbarButton.Pressed, ".hdr-act")
    def _on_hdr_action(self, event: ToolbarButton.Pressed) -> None:
        self._dispatch_header_action(getattr(event.button, "data_action", ""))

    @on(ToolbarButton.Pressed, ".hdr-tab")
    def _on_hdr_tab(self, event: ToolbarButton.Pressed) -> None:
        tab_id = getattr(event.button, "data_tab", "")
        provider = self._header_provider
        if tab_id and provider is not None:
            provider.header_tab_selected(tab_id)

    @on(ToolbarButton.Pressed, "#hdr-more")
    def _on_hdr_more(self, _: ToolbarButton.Pressed) -> None:
        self._open_header_more()

    def _dispatch_header_action(self, action_id: str) -> None:
        provider = self._header_provider
        if action_id and provider is not None:
            provider.header_action(action_id)

    def _open_header_more(self) -> None:
        """Show the rare header actions as a small menu under the ring button."""
        provider = self._header_provider
        screen = self.module_screen(self._active_module)
        spec = provider.header_spec() if isinstance(screen, HeaderProvider) else None
        if not spec or not spec.more:
            return
        # Reuse the existing context menu: one implementation of "list of actions
        # under the cursor" instead of a second ad-hoc popup.

        items = [(item.action, item.label) for item in spec.more if item.enabled]
        if not items:
            return
        button = self.query_one("#hdr-more", ToolbarButton)
        area = button.region
        self.show_context_menu(items, area.x, area.y + area.height, callback=self._on_header_more_choice)

    def _on_header_more_choice(self, action_id: str | None) -> None:
        self._dispatch_header_action(action_id or "")

    def _after_module_switch(self, module_id: str) -> None:
        """Everything a module switch does *outside* the screen itself."""
        # Point the hints row at the new module (its keys and its name).
        self._hints_module = module_id
        self._render_hints()
        # Row 2 of the header belongs to the active screen: rebuild it from the
        # new module's spec (or hide it when the module has none).
        self._refresh_header()
        # Refresh AI-dependent UI whenever we switch to Target: the "🤖 Use AI"
        # checkbox visibility tracks the global ai_enabled, and this must be
        # re-applied when the Target screen is (re)shown — otherwise a checkbox
        # that was hidden while the screen wasn't mounted stays hidden even
        # after the user enables AI globally.
        if module_id == "target":
            self._sync_ai_global()
        # Re-paint any visible toasts on top after the content swap, so they
        # don't end up hidden underneath the freshly-shown tab (Textual's
        # toast rack can sit below a tab's own layers after a switch).
        self.call_after_refresh(self._refresh_notifications)
        # _update_proxy_screen_labels() only refreshes the ProxyScreen label
        # when it IS the active module — so if the proxy was stopped/started
        # while the user was on a different tab (e.g. right after creating a
        # new project, which force-stops the proxy while Dashboard is shown),
        # the label update was skipped and stayed stale until the next actual
        # start/stop toggle. Refresh it explicitly on every switch into Proxy.
        if module_id == "proxy":
            self._update_proxy_screen_labels()

    # ── Module screens: lazy lifecycle (the ScreenHost the manager talks to) ──

    def mounted_modules(self) -> frozenset[str]:
        """ScreenHost: module ids whose screens are in the DOM right now."""
        try:
            switcher = self.query_one(ContentSwitcher)
        except NoMatches:
            return frozenset()
        return frozenset(
            child.id[len(SCREEN_ID_PREFIX) :]
            for child in switcher.children
            if child.id is not None and child.id.startswith(SCREEN_ID_PREFIX)
        )

    def get_module(self, module_id: str) -> Widget | None:
        """ScreenHost: the mounted screen widget for *module_id*, or None."""
        try:
            return self.query_one(f"#{SCREEN_ID_PREFIX}{module_id}")
        except NoMatches:
            return None

    async def mount_module(self, module_id: str, screen_class: type) -> Widget:
        """ScreenHost: build one module screen and mount it into the switcher."""
        switcher = self.query_one(ContentSwitcher)
        kwargs: dict[str, Any] = {}
        if module_id == "proxy":
            # ProxyScreen renders the shared service; other screens build their
            # API themselves in on_mount.
            kwargs["proxy_service"] = self._proxy_service
        screen = screen_class(id=f"{SCREEN_ID_PREFIX}{module_id}", **kwargs)
        # Hidden *before* mounting. A child mounted as visible is painted over the current
        # screen for a frame — ContentSwitcher only hides the children it knows about on
        # its next refresh — which is the startup flash/overlay the owner saw on the
        # Dashboard (a background mount of Target/Proxy while the seed runs). The switcher
        # reveals the screen when `show_module` makes it current.
        screen.display = False
        await switcher.mount(screen)
        # A screen whose first content is assembled over a few message frames
        # (Intruder's tab body, a restored tab) declares `wait_until_ready()`:
        # awaiting it while the screen is STILL hidden means it is revealed
        # complete instead of painting its chrome for a few frames and the body
        # later — the "Intruder opens half-loaded" report.
        wait_ready = getattr(screen, "wait_until_ready", None)
        if callable(wait_ready):
            try:
                await wait_ready()
            except Exception:
                logger.warning("screens: %s not ready before show", module_id, exc_info=True)
        if switcher.current == screen.id:
            screen.display = True
        logger.info("screens: mounted %s", module_id)
        return screen

    async def unmount_module(self, module_id: str) -> None:
        """ScreenHost: take a module screen off the DOM."""
        screen = self.get_module(module_id)
        if screen is None:
            return
        await screen.remove()
        # Drop the cached reference too: otherwise a proxy/target event handler
        # would be handed a widget that is no longer in the tree.
        if module_id == "proxy":
            self._proxy_screen = None
        elif module_id == "target":
            self._target_screen = None
        logger.info("screens: unmounted %s", module_id)

    def show_module(self, module_id: str) -> None:
        """ScreenHost: make the module's screen the visible one."""
        self.query_one(ContentSwitcher).current = f"{SCREEN_ID_PREFIX}{module_id}"

    def busy_modules(self) -> frozenset[str]:
        """ScreenHost: modules whose screen says it has work in flight.

        A scan, a crawl or an attack runs in a worker of its screen; Textual cancels a
        removed node's workers, so unmounting a busy screen silently kills the job — the
        owner's "the scanner stops when I switch modules".
        """
        busy: set[str] = set()
        for module_id in self.mounted_modules():
            screen = self.get_module(module_id)
            check = getattr(screen, "keeps_running", None)
            if check is None:
                continue
            try:
                if check():
                    busy.add(module_id)
            except Exception:  # noqa: BLE001 — a broken probe must not block a switch
                logger.debug("screens: %s keeps_running failed", module_id, exc_info=True)
        return frozenset(busy)

    def hide_module(self, module_id: str) -> None:
        """ScreenHost: stop painting a screen that is not the current one.

        `display = False` keeps the widget in the DOM (its state survives) and stops its
        timers from drawing over the screen that is being mounted. The switcher shows the
        incoming screen right after; the outgoing one is unmounted later, as before.
        """
        screen = self.get_module(module_id)
        if screen is not None and screen.display:
            screen.display = False

    def module_screen(self, module_id: str, expect: type | None = None) -> Any | None:
        """The mounted screen for *module_id*, or None. Never mounts, never raises.

        The read-only half of the lazy-screen API: handlers that used to call
        `query_one(SCREEN_X, X)` ask for the screen and get None when the user is
        in another module. That is a no-op, not an error — the screen reloads
        from storage when it is mounted again.

        ``expect`` defaults to the class the registry mounts for this id, so the
        sanity check survives without every caller importing a screen just to
        pass it (importing four screens at module level used to put the whole
        widget tree, pyarrow included, on the launch path).
        """
        screen = self._screens.screen(module_id)
        if screen is None:
            return None
        expected = expect if expect is not None else get_screen_class(module_id)
        if expected is not None and not isinstance(screen, expected):
            logger.debug(
                "screens: #%s%s is %s, expected %s",
                SCREEN_ID_PREFIX,
                module_id,
                type(screen).__name__,
                expected.__name__,
            )
            return None
        return screen

    async def ensure_module_screen(self, module_id: str, expect: type | None = None) -> Any | None:
        """Get-or-mount the module screen — **without changing what is on screen**.

        Use it from actions and hotkeys that must work no matter which module is
        open ("send to Repeater" needs the Repeater screen to exist, even if the
        user never opened it in this session), and from background work (the
        `--url` seed pre-fills Target).

        It used to call `activate()`, which also *shows* the screen — that is why
        at startup the Target module appeared on top of the Dashboard (T-031).
        Switching modules is `_switch_to()`'s job, not this helper's.

        The same licence gate as `_switch_to()` runs here: the mount paths that
        never reach `_switch_to()` (Send to Scanner, open_recon, background
        pre-fill) would otherwise open a paid screen for a free user. On a
        refusal this returns None and logs — the callers already tell the user
        (their "unavailable" toast, or `_switch_to`'s own notice), so no second
        toast is raised from here.
        """
        feature = module_catalog.license_feature(module_id)
        if feature:
            try:
                from pentool.core.license import get_session_license

                licence = get_session_license()
                allowed = bool(licence.valid and licence.has_feature(feature))
            except Exception:
                # Fail closed: an unverifiable licence must not become a free pass.
                logger.warning(
                    "ensure_module_screen: license check failed for %r, access denied", module_id, exc_info=True
                )
                return None
            if not allowed:
                logger.warning("ensure_module_screen: %r needs %r, access denied", module_id, feature)
                return None
        screen = self.module_screen(module_id, expect)
        if screen is not None:
            return screen
        mounted = await self._screens.ensure(module_id)
        if mounted is not None and expect is not None and not isinstance(mounted, expect):
            return None
        return mounted

    def mark_screen_stale(self, module_id: str) -> None:
        """A project switched while this module was not mounted: reload on mount."""
        self._screens.mark_stale(module_id)

    def require_module_screen(self, module_id: str, expect: type | None = None) -> Any:
        """Like :meth:`module_screen`, but raises :class:`ScreenNotMounted`.

        The drop-in replacement for the old ``query_one(SCREEN_X, X)`` calls:
        every handler around them already reads "the screen may be absent" via
        ``except NoMatches``, and `ScreenNotMounted` is a `NoMatches`. New code
        should prefer :meth:`module_screen` and check for None.
        """
        screen = self.module_screen(module_id, expect)
        if screen is None:
            raise ScreenNotMounted(f"module screen {module_id!r} is not mounted")
        return screen

    async def _reload_mounted_screen(self, module_id: str, screen: Widget, *, is_new: bool = False) -> None:
        """LazyScreenManager callback: refresh a screen that came back stale."""
        await self._pm.reload_screen(module_id, screen, is_new=is_new)

    def get_proxy(self) -> ProxyServer | None:
        return self._proxy

    def get_proxy_api(self) -> ProxyAPI:
        return self._proxy_api

    async def health(self) -> dict[str, Any]:
        """Return a health-check dict for monitoring / diagnostics.

        Checks:
          - DB connection (via proxy_service)
          - Proxy status (running / stopped)
          - EventBus subscriber count
          - Spider activity
          - AI server status

        Returns a dict suitable for ``pentool status --verbose``.
        """
        status: dict[str, Any] = {
            "app": "Pentool",
            "version": __version__,
            "proxy_running": bool(self._proxy and self._proxy.is_running),
            "proxy_port": self._proxy.port if self._proxy else self._cfg.proxy_port,
            "spider_active": self.is_spider_active(),
            "project_loaded": self._project_loaded,
            "active_module": self._active_module,
        }
        # DB health
        try:
            if self._proxy_service is not None:
                await self._proxy_service._storage.count()
                status["db"] = "ok"
            else:
                status["db"] = "not_initialized"
        except Exception as e:
            status["db"] = f"error: {e}"

        # EventBus stats
        try:
            bus = get_event_bus()
            s = bus.stats()
            status["eventbus_handlers"] = s.get("total_handlers", 0)
            status["eventbus_history"] = s.get("history_size", 0)
        except Exception as exc:
            # The fields simply will not appear in the output — but the status reader
            # must understand that their absence means "we failed", not "no bus".
            status["eventbus"] = f"error: {exc}"

        # AI status
        try:
            from pentool.services.ai.factory import is_ai_running

            status["ai_running"] = is_ai_running()
        except Exception:
            status["ai_running"] = False

        return status

    def _on_storage_error(self, message: str) -> None:
        """Show error notify when ProxyService fails to open DB (locked/unwritable)."""
        self.notify(
            f"{message}. Requests will not be saved until this is fixed — "
            f"check that no other Pentool instance has this project open.",
            severity="error",
            timeout=8,
        )

    def show_context_menu(
        self,
        items: list[tuple[str, str]],
        x: int,
        y: int,
        callback=None,
    ) -> None:
        from pentool.tui.widgets.context_menu import ContextMenu

        for old in self.query("ContextMenu"):
            old.remove()
        menu = ContextMenu(items, x, y, callback=callback)
        self.mount(menu)
        menu.focus()

    @property
    def db_path(self) -> str:
        """Path to the SQLite database (public access for screens)."""
        return self._cfg.db_path

    async def load_custom_header(self) -> None:
        """Load the open project's custom request header and push it to the proxy.

        The header lives in the project database, so this runs on startup and on
        every project switch. The daemon proxy has its own process: the active
        header is pushed over the command socket (see ``sync_custom_headers``).
        """
        try:
            from pentool.services.custom_header import load_and_apply

            await load_and_apply(self.db_path, config=self._cfg)
        except Exception:
            # A broken header setting must not prevent the project from opening;
            # keep the previous active value, but leave the reason in the log.
            logger.warning("custom header not loaded for %s", self.db_path, exc_info=True)
        self.sync_custom_headers()

    def sync_custom_headers(self) -> None:
        """Push the active custom header into the proxy process (if it supports it)."""
        proxy = self._proxy
        setter = getattr(proxy, "set_custom_headers", None)
        if not callable(setter):
            return
        try:
            setter(get_headers())
        except Exception:
            logger.debug("custom header not pushed to proxy", exc_info=True)

    async def load_host_limit(self) -> None:
        """Load the open project's per-host request limit into the process limiter.

        The limit lives in the project database, so it is read on startup and on
        every project switch. The scanning modules (Scanner, Intruder, Recon,
        Spider) read the process-wide limiter before each target request.
        """
        try:
            from pentool.services.host_limit import load_and_apply

            await load_and_apply(self.db_path)
        except Exception:
            # A broken limit setting must not prevent the project from opening;
            # keep the previous limit active and leave the reason in the log.
            logger.warning("host request limit not loaded for %s", self.db_path, exc_info=True)

    def action_toggle_intercept(self) -> None:
        if self._proxy is None:
            return
        enabled = not self._proxy.intercept_enabled
        # Use thread-safe method — proxy loop runs in a separate thread,
        # direct assignment can cause a race condition (R-fix: intercept bug)
        self._proxy.set_intercept(enabled)
        logger.info("APP: intercept toggled → %s (thread-safe)", enabled)
        self._update_status()
        self._update_proxy_screen_labels()

    # -- Proxy start/stop/toggle lives in ProxyRuntimeMixin (tui/mixins/proxy_runtime.py)

    def _setup_signal_handlers(self) -> None:
        """Register SIGTERM/SIGINT for graceful shutdown (10.2).

        signal.signal() only works in the main thread. On SIGTERM
        we call action_quit() via loop.call_soon_threadsafe — this is safe
        from a signal handler since it is called in the asyncio event loop context.
        """

        def _handle_signal(signum: int, frame: object) -> None:
            sig_name = signal.Signals(signum).name
            logger.info("APP: received %s — initiating graceful shutdown", sig_name)
            # Use call_soon_threadsafe — safe from any context,
            # including signal handlers in the main thread.
            try:
                loop = asyncio.get_running_loop()
                loop.call_soon_threadsafe(self.action_quit)
            except Exception:
                # Last resort — just exit
                import sys as _sys

                _sys.exit(0)

        try:
            signal.signal(signal.SIGTERM, _handle_signal)
            # SIGINT is already handled by Textual (KeyboardInterrupt → exit),
            # override for consistent behavior
            signal.signal(signal.SIGINT, _handle_signal)
            logger.debug("APP: SIGTERM/SIGINT handlers installed")
        except (OSError, ValueError) as e:
            # ValueError if not main thread, OSError on Windows
            logger.debug("APP: could not install signal handlers: %s", e)

    async def _prewarm_ca(self) -> None:
        """Pre-generate CA certificate at application startup (background).

        load_or_create_ca() creates files if they don't exist — this can take 0.5-2s
        (RSA keygen). Calling here ensures the certificate is ready by the time
        Start Proxy is pressed and proxy.start() doesn't slow down.
        """
        loop = asyncio.get_running_loop()
        try:
            from pentool.utils.cert import load_or_create_ca

            # Run synchronous generation in executor to avoid blocking TUI
            cert_dir = self._cfg.cert_dir
            await loop.run_in_executor(None, load_or_create_ca, cert_dir)
            logger.info("APP: CA certificate pre-warmed from %s", cert_dir)
        except Exception as exc:
            logger.warning("APP: CA pre-warm failed: %s", exc)

    # Note: _proxy_main, _stop_proxy, _stop_proxy_async now live in
    # ProxyRuntimeMixin (tui/mixins/proxy_runtime.py).

    # Sprint 3: _on_proxy_request and _proxy_request_done_cb removed — proxy emits via EventBus,
    # app subscribes to ProxyRequestCaptured / ProxyRequestCompleted → _on_bus_proxy_captured/completed

    _SCREEN_RESOLVE_INTERVAL = 2.0

    def _get_proxy_screen(self):
        """Cached Proxy screen; re-resolves every interval. None = not mounted."""
        return self._get_cached_screen("proxy", "_proxy_screen")

    def _get_target_screen(self):
        """Cached Target screen; re-resolves every interval. None = not mounted."""
        return self._get_cached_screen("target", "_target_screen")

    def _get_cached_screen(self, module_id: str, cache_attr: str):
        _ts_attr = f"_screen_resolve_{cache_attr}"
        _last = getattr(self, _ts_attr, 0.0)
        now = time.monotonic()
        # Cache hit within the interval → reuse without re-querying.
        if now - _last < self._SCREEN_RESOLVE_INTERVAL:
            return getattr(self, cache_attr)
        setattr(self, _ts_attr, now)
        # Lazy screens: the module is usually not mounted, and `module_screen`
        # answers None without raising. Cache that None so we DON'T re-hunt on
        # every request — this is the anti-spam that stops the
        # query_one→NoMatches→log loop under load.
        screen = self.module_screen(module_id)
        setattr(self, cache_attr, screen)
        return screen

    @on(ProxyRequestAdded)
    def on_proxy_request_added(self, msg: ProxyRequestAdded) -> None:
        """Proxy captured a new request → update ProxyScreen.

        NOTE: must stay in the App class (not a mixin) — Textual only
        introspects the direct App class for `@on(...)` handlers and would
        silently skip a mixin MRO handler, breaking live history rows.
        """
        if not (self._proxy and self._proxy.is_running):
            return
        try:
            screen = self._get_proxy_screen()
            if screen is None:
                return  # quiet no-op — screen not mounted; do NOT log each call
            screen.add_request_row(msg.req)
            if self._proxy and self._proxy.intercept_enabled:
                screen.show_intercepted_request(msg.req)  # type: ignore[arg-type]
        except NoMatches as e:
            # The Intercept tab is not in the tree — the screen is still being built.
            # That is expected and must stay quiet: an entry for every proxy
            # request would drown the log.
            logger.debug("on_proxy_request_added: panel not mounted: %s", e)
        except Exception:
            # Anything else here is a defect: the request did not appear in history
            # although the proxy caught it. A traceback is needed, and needed per
            # request — a broken row path is the whole traffic.
            logger.exception("on_proxy_request_added: row not added")

    @on(ProxyRequestDone)
    def on_proxy_request_done(self, msg: ProxyRequestDone) -> None:
        """Proxy completed a request/response cycle → update the row and SiteMap."""
        # Remove from pending — the next request with this id will pass through again
        req_id = getattr(msg.req, "id", None)
        with self._pending_done_lock:
            self._pending_done_ids.discard(req_id)
        # Guard: msg.req must be InterceptedRequest
        if not isinstance(msg.req, InterceptedRequest):
            logger.warning("on_proxy_request_done: msg.req is %s, skipping", type(msg.req))
            return
        try:
            screen = self._get_proxy_screen()
            if screen is None:
                # Proxy screen is not mounted (Dashboard is open, `--smart` start, or the
                # user is on another module). Storage used to live in the screen, so the
                # traffic was NOT recorded at all — the host with its request and response
                # never reached HTTP history. Store the completed exchange here instead:
                # one row per request/response, same service, no duplicates with the
                # screen path (which writes on capture, not on completion).
                if self._proxy_service is not None:
                    self.run_worker(
                        self._proxy_service.store_request(msg.req),
                        exclusive=False,
                        exit_on_error=False,
                    )
                return
            screen.update_request_row(msg.req)
            if self._proxy and self._proxy.intercept_enabled:
                screen.show_intercept_response(msg.req)  # type: ignore[arg-type]
        except NoMatches as e:
            # The response panel is not in the tree — the screen is still being
            # built; quiet, as for a new request above.
            logger.debug("on_proxy_request_done: panel not mounted: %s", e)
        except Exception:
            # The row stayed without a status and a response: history shows "—"
            # instead of a code, and there are no other traces of the failure.
            logger.exception("on_proxy_request_done: row not updated")
        # Auto-build SiteMap
        self.post_message(SendToTarget(msg.req))

    @on(SendToTarget)
    def on_send_to_target(self, msg: SendToTarget) -> None:
        try:
            target = self._get_target_screen()
            if target is None:
                # Target is lazy: the user works in Proxy/Dashboard most of the time, and the
                # site map used to stop growing exactly then (the owner's report). Feed the map
                # through the API instead — TargetScreen reads the same DB on mount.
                self._add_request_to_sitemap(msg.req)
                return
            target.add_request_from_proxy(msg.req)
        except NoMatches as e:
            # The Target tree is not mounted yet — quiet, as above.
            logger.debug("on_send_to_target: tree not mounted: %s", e)
        except Exception:
            # The request did not get into the site tree: the user sees an empty
            # Target with live traffic in Proxy, and there is no other trace.
            logger.exception("on_send_to_target: request not added to sitemap")

    # ── Site map without the Target screen ────────────────────────────────────

    def _sitemap_api_for_project(self):
        """A `TargetAPI` bound to the open project, independent of the Target screen.

        The site map is part of the project database, not of a widget: keeping one API
        instance lets captured traffic feed it while Target is unmounted (the screen is
        created lazily and reads the same table on mount).
        """
        db = str(getattr(self, "db_path", "") or "")
        if not db:
            return None
        cached = getattr(self, "_sitemap_api_cache", None)
        if cached is not None and getattr(self, "_sitemap_db", "") == db:
            return cached
        if cached is not None:
            try:
                self.run_worker(cached.close(), exclusive=False, exit_on_error=False, name="sitemap-close")
            except Exception:
                logger.warning("sitemap: previous project API not closed", exc_info=True)
        from pentool.api.target_api import TargetAPI

        self._sitemap_api_cache = TargetAPI(db_path=db)
        self._sitemap_db = db
        return self._sitemap_api_cache

    def _add_request_to_sitemap(self, req) -> bool:
        """Add one captured request to the site map when the Target screen is absent."""
        try:
            api = self._sitemap_api_for_project()
            if api is None:
                return False
            from pentool.utils.parser import ParsedRequest

            parsed = (
                req
                if isinstance(req, ParsedRequest)
                else ParsedRequest(method=req.method, url=req.url, headers=req.headers, body=req.body)
            )
            api.add_request(parsed)
            self._schedule_sitemap_save(api)
            return True
        except Exception:
            # Live traffic but an empty Target tree has no other visible symptom.
            logger.exception("sitemap: captured request not added (Target screen unmounted)")
            return False

    def _schedule_sitemap_save(self, api) -> None:
        """Persist the map in one debounced batch instead of a write per request."""
        if getattr(self, "_sitemap_save_timer", None) is not None:
            return

        def _flush() -> None:
            self._sitemap_save_timer = None
            current = getattr(self, "_sitemap_api_cache", None)
            target_api = current if current is not None else api
            try:
                self.run_worker(target_api.save(), exclusive=False, exit_on_error=False, name="sitemap-save")
            except Exception:
                logger.exception("sitemap: batch not saved")

        try:
            self._sitemap_save_timer = self.set_timer(2.0, _flush)
        except Exception:
            logger.warning("sitemap: save timer not scheduled", exc_info=True)

    def _add_raw_to_target(self, raw: str) -> None:
        try:
            from pentool.utils.parser import parse_http_request

            req = parse_http_request(raw)
            target = self._get_target_screen()
            if target is None:
                # Same reason as `on_send_to_target`: the map must grow even when the
                # Target screen is not mounted.
                if req is not None:
                    self._add_request_to_sitemap(req)
                return
            target.add_request_from_proxy(req)
        except NoMatches as e:
            logger.debug("_add_raw_to_target: tree not mounted: %s", e)
        except Exception:
            # The raw request was not parsed or did not land in SiteMap: the Target
            # screen lags behind what was actually sent.
            logger.exception("_add_raw_to_target: raw request not added")

    @on(SendToRepeater)
    async def on_send_to_repeater(self, msg: SendToRepeater) -> None:
        try:
            await self.deliver_to_repeater(msg.raw)
        except Exception as exc:
            from pentool.core.error_guard import err

            err(exc, "Send to Repeater", self, severity="error")

    async def deliver_to_repeater(self, raw: str) -> None:
        """Open a new Repeater tab with `raw`, reveal it and record it in Target."""
        # Get-or-mount: the user may never have opened Repeater in this run,
        # and "Send to Repeater" must still work — that is what the helper is
        # for. The switch right after only reveals it.
        repeater = await self.ensure_module_screen("repeater")
        if repeater is None:
            self.notify("Repeater is unavailable", severity="error")
            return
        repeater.load_request_in_new_tab(raw)
        self.action_switch_module("repeater")
        self.call_after_refresh(self._focus_repeater_editor, repeater)
        self.notify("→ Repeater", severity="information")
        self._add_raw_to_target(raw)

    # ── Recon row → the current project, the browser, Repeater ───────────────

    def visit_url_for_repeater(self, url: str, method: str = "GET") -> None:
        """Open a Recon row the way `--url` opens a target, but in THIS project.

        The visit runs in an App worker: the context-menu callback must not wait
        for the browser (it runs on the app message pump), and a screen worker
        would be cancelled if the user switches module mid-fetch. The captured
        request — or a plain GET when nothing was captured — is then sent to
        Repeater; the host is already in Target.
        """
        try:
            self.notify(f"Opening {url} in the browser through the proxy…", timeout=3)
            self.run_worker(
                self._visit_url_for_repeater(url, method),
                name="visit-for-repeater",
                group="recon-visit",
                exclusive=False,
                exit_on_error=False,
            )
        except Exception:
            logger.exception("visit-for-repeater: worker not started for %s", url)

    async def _visit_url_for_repeater(self, url: str, method: str) -> None:
        from pentool.utils.parser import ParsedRequest, build_http_request

        raw: str | None = None
        try:
            raw = await self.visit_url_in_project(url)
        except Exception:
            logger.exception("visit-for-repeater: browser visit failed for %s", url)
        if not raw:
            raw = build_http_request(ParsedRequest(method=(method or "GET").upper(), url=url, headers={}))
        try:
            await self.deliver_to_repeater(raw)
        except Exception as exc:
            from pentool.core.error_guard import err

            err(exc, "Send to Repeater", self, severity="error")

    async def visit_url_in_project(self, url: str, *, timeout: float = 140.0) -> str | None:
        """Visit `url` through the built-in browser in the CURRENT project.

        The `--url` capture path without creating/switching a project:
        the URL goes into Target/SiteMap first, the proxy is started if needed,
        Lightpanda fetches the page through it (plain HTTP when the browser is
        not installed), the traffic lands in HTTP History + Target, and the raw
        request of the captured exchange is returned. `None` means nothing was
        captured — the caller decides on a fallback request.
        """
        from pentool.utils.parser import ParsedRequest
        from pentool.utils.urls import host_of, normalize_url

        target_url = normalize_url(url)
        host = host_of(target_url)
        if not host:
            logger.warning("visit: not a URL: %r", url)
            return None

        # Target first: even a slow or failed browser fetch must leave the host in
        # the project tree ("the subdomain is not in Target").
        try:
            await self._add_url_to_target_and_flush(ParsedRequest(method="GET", url=target_url))
        except Exception:
            logger.exception("visit: %s not added to Target", target_url)

        try:
            from pentool.tui.mixins.auto_scope import _force_scope_host

            _force_scope_host(host, self)
        except Exception:
            logger.exception("visit: scope failed for %s", target_url)

        if getattr(self, "_proxy", None) is None:
            logger.warning("visit: no proxy — %s cannot be captured", target_url)
            return None
        try:
            if not self._proxy.is_running:
                self._start_proxy(notify=False)
        except Exception:
            logger.exception("visit: proxy start failed for %s", target_url)

        try:
            loop = asyncio.get_running_loop()
            ok = await asyncio.wait_for(
                loop.run_in_executor(None, self._do_browser_fetch_sync, [target_url]),
                timeout=timeout,
            )
        except Exception:
            logger.warning("visit: browser fetch failed for %s", target_url, exc_info=True)
            ok = False
        if ok:
            try:
                self.call_after_refresh(self._refresh_target_tree)
            except Exception:
                logger.debug("visit: Target refresh not scheduled", exc_info=True)

        raw = await self._captured_raw_request(target_url)
        if raw is None:
            logger.info("visit: no captured request for %s", target_url)
        return raw

    async def _captured_raw_request(self, url: str, *, wait_s: float = 4.0) -> str | None:
        """Wait for the proxy to store the exchange for `url`; return it as raw HTTP.

        Completion events are delivered to the app after the browser exits, so
        the row may appear a moment later. Exact URL wins over another path of
        the same host; CONNECT tunnels are ignored.
        """
        from urllib.parse import urlparse

        from pentool.utils.parser import ParsedRequest, build_http_request
        from pentool.utils.urls import host_of, normalize_url

        service = getattr(self, "_proxy_service", None)
        if service is None:
            return None
        wanted = normalize_url(url)
        wanted_host = host_of(wanted)
        if not wanted_host:
            return None

        def same_url(candidate: str, reference: str) -> bool:
            try:
                a, b = urlparse(candidate), urlparse(reference)
            except ValueError:
                return False
            return (
                a.scheme.lower(),
                (a.hostname or "").lower(),
                a.port,
                a.path or "/",
                a.query,
            ) == (
                b.scheme.lower(),
                (b.hostname or "").lower(),
                b.port,
                b.path or "/",
                b.query,
            )

        deadline = time.monotonic() + max(wait_s, 0.0)
        chosen: dict | None = None
        while True:
            rows: list[dict] = []
            try:
                rows = await service.get_history(offset=0, limit=100, desc=True)
            except Exception:
                logger.debug("visit: history not read", exc_info=True)
            matches = [
                row
                for row in rows
                if str(row.get("method") or "").upper() != "CONNECT"
                and host_of(str(row.get("url") or "")) == wanted_host
            ]
            if matches:
                exact = [row for row in matches if same_url(str(row.get("url") or ""), wanted)]
                chosen = (exact or matches)[0]
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.1)
        if chosen is None:
            return None

        try:
            entry = await service.get_full_entry(int(chosen["id"]))
        except Exception:
            logger.debug("visit: full history entry not read", exc_info=True)
            entry = None
        if not entry:
            return None
        headers = entry.get("request_headers") or {}
        if not isinstance(headers, dict):
            headers = {}
        request = ParsedRequest(
            method=str(entry.get("method") or "GET").upper(),
            url=str(entry.get("url") or wanted),
            headers={str(name): str(value) for name, value in headers.items()},
            body=str(entry.get("request_body") or ""),
        )
        return build_http_request(request)

    @on(SendToIntruder)
    async def on_send_to_intruder(self, msg: SendToIntruder) -> None:
        try:
            intruder = await self.ensure_module_screen("intruder")
            if intruder is None:
                self.notify("Intruder is unavailable", severity="error")
                return
            intruder.load_request(msg.raw)
            self.action_switch_module("intruder")
            self.notify("Sent to Intruder", severity="information", timeout=2)
            self._add_raw_to_target(msg.raw)
        except Exception as exc:
            from pentool.core.error_guard import err

            err(exc, "Send to Intruder", self, severity="error")

    @on(SyncScopeToTarget)
    def on_sync_scope_to_target(self, msg: SyncScopeToTarget) -> None:
        try:
            target = self.require_module_screen("target")
            api = target._get_api()
            api.sitemap.set_in_scope(msg.host, msg.in_scope)
            # Rebuild the tree from the in-memory sitemap only — NOT
            # target._load_sitemap(), which does a full api.load() from
            # the DB. The sitemap is persisted in batches of 20 rows
            # (see target/screen.py _do_save_sitemap), so any host/path
            # added in-memory since the last batch save would be wiped
            # out by that reload, making a simple "Add to Scope" click
            # from Proxy appear to clear the whole Target tree.
            target._refresh_tree()
            # Persist the scope change right away — without this, the
            # in-memory-only mutation above can be silently discarded by a
            # later full api.load() from the DB (e.g. on project import),
            # making the scope change from Proxy appear to have never
            # happened once the project is reloaded.
            self.run_worker(api.save(), exclusive=False)
        except NoMatches as e:
            # The Target screen is not in the tree (the project is just opening) —
            # scope from Proxy still landed in ProxyServer, nothing is lost.
            logger.debug("on_sync_scope_to_target: screen not mounted: %s", e)
        except Exception:
            # The Scope toggle from Proxy did not reach the Target tree: the user
            # sees that the checkbox did not take effect, and this click gets no
            # second attempt.
            logger.exception("on_sync_scope_to_target: scope not applied to sitemap")

    @on(SyncScopeToProxy)
    def on_sync_scope_to_proxy(self, msg: SyncScopeToProxy) -> None:
        """Mirror a scope change made in TargetScreen into ProxyServer.scope.

        Symmetric counterpart of on_sync_scope_to_target — without this,
        adding/removing a host to scope from the Target module never
        reached ProxyServer.scope (one-way sync bug).
        """
        try:
            proxy = self._proxy
            if proxy is None:
                return
            scope = list(proxy.scope)
            if msg.in_scope:
                if msg.host not in scope:
                    scope.append(msg.host)
                    proxy.set_scope(scope)
            else:
                if msg.host in scope:
                    scope.remove(msg.host)
                    proxy.set_scope(scope)
            # Keep Config.scope (persisted on disk) in sync too
            try:
                self._cfg.scope = list(proxy.scope)
                self._cfg.save()
            except OSError as e:
                # The disk is unavailable or config.yaml was not written: in memory
                # the scope is new, on disk it is old, and the next start returns it.
                logger.warning("on_sync_scope_to_proxy: failed to save config: %s", e)
            # Persist per-project (DB) too — otherwise a scope change made
            # from Target only lived in Config (global) and proxy.scope
            # (in-memory), and got silently overwritten by whatever the
            # project's own project_settings row said on the next project
            # switch (see ProxyScreen._load_scope_setting).
            try:
                proxy_screen = self.require_module_screen("proxy")
                self.run_worker(proxy_screen.save_scope_setting(list(proxy.scope)))
            except NoMatches as e:
                # The Proxy screen is not in the tree — persisting to the project was
                # skipped; the old setting will come back on the next project switch.
                logger.debug("on_sync_scope_to_proxy: failed to persist scope per-project: %s", e)
            # Refresh Proxy screen's ScopeToggle state if mounted
            try:
                from pentool.tui.widgets.proxy_filter_bar import ProxyFilterBar
                from pentool.tui.widgets.toolbar_button import ToolbarButton

                proxy_screen = self.require_module_screen("proxy")
                st = proxy_screen.query_one("#filter-bar", ProxyFilterBar).query_one("#fb-scope", ToolbarButton)
                if not bool(proxy.scope):
                    st.add_class("disabled")
                else:
                    st.remove_class("disabled")
            except NoMatches as exc:
                # The Scope button on the Proxy screen keeps its previous state —
                # that is, it shows exactly the opposite of what is saved.
                # `NoMatches` here means either the screen, the filter bar or the
                # button itself is not in the tree yet; this chain has no other causes.
                logger.debug("on_sync_scope_to_proxy: scope toggle not refreshed: %s", exc)
        except NoMatches as e:
            # Only `self.query_one(SCREEN_PROXY, ...)` above can land here — there
            # is no Proxy screen, so there is nothing to synchronise.
            logger.debug("on_sync_scope_to_proxy: proxy screen not mounted: %s", e)
        except Exception:
            # Scope is updated in one place and not in the other: Target and Proxy
            # will start to diverge, and that is exactly the one-way bug this
            # handler was written for.
            logger.exception("on_sync_scope_to_proxy: scope not mirrored")

    @on(SendHostToScanner)
    async def on_send_host_to_scanner(self, msg: SendHostToScanner) -> None:
        try:
            from pentool.tui.screens.scanner.screen import ScannerScreen

            scanner = await self.ensure_module_screen("scanner", ScannerScreen)
            if scanner is None:
                self.notify("Scanner is unavailable", severity="error")
                return
            host = msg.host
            url = f"https://{host}" if not host.startswith("http") else host
            # Pass url directly to action_new_tab — it will store in state.pending_target
            # and apply in _fill_settings when Input is already mounted.
            # `claim_pristine=True` (BUG-44): the untouched example tab is scaffolding, so
            # the host takes its place instead of landing in a second, inactive tab.
            scanner.action_new_tab(initial_url=url, claim_pristine=True)
            self.action_switch_module("scanner")
            self.notify(f"✓ {host} → Scanner (new tab, F5 to start)", timeout=3)
            logger.info("SendHostToScanner: host=%s url=%s", host, url)
        except Exception as exc:
            from pentool.core.error_guard import err

            err(exc, "SendHostToScanner", self, severity="error")

    @on(SendToScanner)
    async def on_send_to_scanner(self, msg: SendToScanner) -> None:
        try:
            from pentool.tui.screens.scanner.screen import ScannerScreen

            scanner = await self.ensure_module_screen("scanner", ScannerScreen)
            if scanner is None:
                self.notify("Scanner is unavailable", severity="error")
                return
            # Each "Send to Scanner" opens a new tab so as not to overwrite
            # data from an already running scan (bug: old findings were loaded).
            # `claim_pristine=True` (BUG-44): an untouched example tab is scaffolding and is
            # replaced by the request instead of leaving the user on the example tab while
            # the URL lands in a second one.
            first_url = msg.urls.splitlines()[0].strip() if msg.urls.strip() else msg.urls
            scanner.action_new_tab(initial_url=first_url, claim_pristine=True)
            self.action_switch_module("scanner")
            count = len(msg.urls.splitlines())
            self.notify(f"Sent {count} URL(s) to Scanner (new tab)", severity="information", timeout=2)
        except Exception as exc:
            from pentool.core.error_guard import err

            err(exc, "Send to Scanner", self, severity="error")

    # ── Recon (PRO): one entry point for every "send to Recon" surface ─────────

    async def open_recon(self, target: str, mode: str = "domain", run: bool = False) -> bool:
        """Send *target* (a host or URL) to the Recon module and optionally start a stage.

        FREE code never imports PRO symbols: the Recon screen is resolved by module id
        and asked to `prepare_recon(...)` if it has that hook. The licence check runs
        first, so a free user gets an explanation instead of a module that refuses to
        start, and the context menu hides the items entirely when `ai_discovery` is
        not granted.

        Args:
            target: host or URL taken from the request/user input.
            mode: `domain` (pre-fill only), `subdomains`, `endpoints`, `realip`,
                `fuzz` or `full`.
            run: start the run immediately for the non-`domain` modes.

        Returns:
            True when Recon accepted the target.
        """
        from pentool.core.license import get_session_license

        license_info = get_session_license()
        if license_info is None or not license_info.has_feature("ai_discovery"):
            self.notify(
                "Recon is a PRO feature — activate a licence (Settings → License) to use it.",
                severity="warning",
                timeout=4,
            )
            return False

        screen = await self.ensure_module_screen("recon")
        if screen is None:
            self.notify("Recon module is unavailable (PRO package not installed).", severity="error", timeout=4)
            return False

        prepare = getattr(screen, "prepare_recon", None)
        if prepare is None:
            self.notify("This build of Recon cannot accept a target.", severity="error", timeout=4)
            return False

        self.action_switch_module("recon")
        try:
            started = prepare(target, mode=mode, run=run)
            if started is False:
                return False
        except TypeError as exc:
            # An older PRO screen without the new keyword arguments: fall back to the
            # plain target-only call rather than dropping the user's request.
            logger.debug("open_recon: falling back to target-only call: %s", exc)
            prepare(target)
        return True

    @on(SendRequestToScanner)
    async def on_send_request_to_scanner(self, msg: SendRequestToScanner) -> None:
        try:
            from pentool.tui.screens.scanner.screen import ScannerScreen

            scanner = await self.ensure_module_screen("scanner", ScannerScreen)
            if scanner is None:
                self.notify("Scanner is unavailable", severity="error")
                return
            scanner.action_new_tab(seed_request=msg.request, claim_pristine=True)
            self.action_switch_module("scanner")
            url = getattr(msg.request, "url", "?")
            self.notify(f"Sent to Scanner: {url[:60]}", severity="information", timeout=2)
        except Exception as exc:
            from pentool.core.error_guard import err

            err(exc, "SendRequestToScanner", self, severity="error")

    @on(SendUrlToTarget)
    async def on_send_url_to_target(self, msg: SendUrlToTarget) -> None:
        try:
            # The `--url` seed lands here; Target must exist even though the user
            # has not opened it, or the URL would be silently dropped.
            await self._add_url_to_target_and_flush(msg.req)
        except Exception:
            # The URL from --url never made it into the site tree.
            logger.exception("on_send_url_to_target: url not added")

    async def _add_url_to_target_and_flush(self, req) -> None:
        """Put one URL into the Target site map and persist it.

        Used by the `--url` seed and by a Recon row opened in the browser: the
        host must be in Target even when the Target screen was never opened, and
        the write has to be on disk before a restart (one host never reaches the
        batched-flush threshold).
        """
        target = await self.ensure_module_screen("target")
        if target is None:
            logger.warning("url not added to Target: screen unavailable (%s)", getattr(req, "url", "?"))
            return
        # A freshly mounted Target reads the project's site map in a worker, and that
        # read *clears* the in-memory nodes. Adding the URL before it finishes put the
        # host into a map that was then replaced by the (empty) database read — the
        # host never landed ("with --url Target stays empty").
        wait_ready = getattr(target, "wait_sitemap_ready", None)
        if wait_ready is not None:
            await wait_ready()
        target.add_request_from_proxy(req)
        # The `--url` seed adds ONE host, so the debounced flush may never run
        # before the user restarts: write it through now, otherwise the new
        # project opens with an empty Target tree ("the host does not land").
        flush = getattr(target, "flush_sitemap", None)
        if flush is not None:
            await flush()

    @on(ProxyLoadProject)
    def on_proxy_load_project(self, msg: ProxyLoadProject) -> None:
        """Reload the ProxyScreen table after loading a project."""
        try:
            screen = self.require_module_screen("proxy")
            screen.load_from_project()
        except NoMatches as e:
            # The Proxy screen is not in the tree — there is nothing to load, the
            # table will be assembled when it mounts.
            logger.debug("on_proxy_load_project: screen not mounted: %s", e)
        except Exception:
            # The table is left over from the previous project: the open project and
            # what Proxy shows are different databases.
            logger.exception("on_proxy_load_project: table not reloaded")

    @on(ConfigChanged)
    def on_config_changed(self, msg: ConfigChanged) -> None:
        """Apply config changes to ProxyServer and StatusBar (R-16).

        Called when SettingsScreen saves settings via cfg.update().
        ProxyServer updates port/host — but does not restart automatically,
        the user must restart the proxy manually.
        """
        fields = msg.fields
        if not isinstance(fields, dict):
            logger.warning("APP: on_config_changed: unexpected fields type %s", type(fields))
            return
        logger.info("APP: config changed: %s", list(fields.keys()))
        if self._proxy:
            if "proxy_host" in fields:
                self._proxy.host = fields["proxy_host"]
            if "proxy_port" in fields:
                self._proxy.port = fields["proxy_port"]
        self._update_status()
        if fields.get("proxy_host") or fields.get("proxy_port"):
            self.notify(
                "Proxy settings updated — restart proxy to apply",
                severity="information",
                timeout=4,
            )
        # Apply theme if changed (skip if already the correct theme — avoids
        # double-render when SettingsScreen sets self.app.theme directly and then
        # also saves to config which fires this observer).
        if "theme" in fields:
            try:
                new_theme = fields["theme"]
                if getattr(self, "theme", None) != new_theme:
                    self.theme = new_theme
            except InvalidThemeError as exc:
                # The user has just saved a theme and expects it to be applied;
                # otherwise Textual's refusal of the theme name goes unnoticed.
                logger.debug("config: theme %r not applied: %s", fields.get("theme"), exc)
        # Opacity is a CSS-variable input, not a theme: re-run the stylesheet
        # variable pass so the translucent surfaces take effect immediately.
        if "ui_opacity" in fields:
            self.apply_ui_opacity()
        if "terminal_opacity" in fields:
            from pentool.utils import terminal_opacity

            terminal_opacity.apply_on_start()
        # Restart the auto-save timer if the relevant fields have changed.
        # Use call_after_refresh so the current message-dispatch cycle finishes
        # before we touch the timer (avoids a race where stop() is called on a
        # timer that is still mid-fire).
        if "auto_save_enabled" in fields or "auto_save_interval" in fields:
            self.call_after_refresh(self._setup_auto_save)
        # Global AI master-switch (Settings → AI): when toggled, start the MCP
        # server (or stop it) and show/hide AI-dependent UI across modules.
        # start_ai/stop_ai are async and run as workers so the TUI stays live.
        if "ai_enabled" in fields:
            self._sync_ai_global()

    def _update_status(self) -> None:
        try:
            bar = self.query_one(StatusBar)
            running = bool(self._proxy and self._proxy.is_running)
            port = self._proxy.port if self._proxy else self._cfg.proxy_port
            bar.set_proxy_status(running, port)
        except Exception as e:
            logger.debug("_update_status: %s", e)

    def _update_dashboard_proxy_status(self, running: bool) -> None:
        try:
            dashboard = self.require_module_screen("dashboard")
            dashboard.update_proxy_status(running)
        except Exception as exc:
            # The proxy is already started/stopped; the dashboard will be left with
            # the previous state — the most noticeable of the "stuck" indicators.
            logger.debug("dashboard proxy status not updated: %s", exc)

    def _sync_ai_global(self) -> None:
        """Drive the MCP server + publish AiModeChanged on the EventBus.

        Each module subscribes to the event itself and hides/shows its own
        AI elements (Intruder, Scanner, Target, Dashboard).
        """
        ai_on = bool(getattr(self._cfg, "ai_enabled", False))

        # 1. MCP server — start/stop
        from pentool.services.ai.factory import is_ai_running as _is_ai_running

        if ai_on and not _is_ai_running():
            from pentool.services.ai.factory import start_ai as _start_ai

            self.run_worker(_start_ai(self._cfg))
        elif not ai_on and _is_ai_running():
            from pentool.services.ai.factory import stop_ai as _stop_ai

            self.run_worker(_stop_ai())

        # 2. Notify every module through the EventBus
        from pentool.core.event_bus import get_event_bus
        from pentool.core.events import AiModeChanged

        get_event_bus().emit(AiModeChanged(enabled=ai_on))

    def _start_ai_if_enabled(self) -> None:
        """On app startup: start the MCP server if the global AI switch is on."""
        self._sync_ai_global()

    def _update_proxy_screen_labels(self) -> None:
        try:
            if self._active_module == "proxy":
                screen = self.require_module_screen("proxy")
                running = bool(self._proxy and self._proxy.is_running)
                port = self._proxy.port if self._proxy else self._cfg.proxy_port
                screen.update_proxy_label(running, port)
                intercept = bool(self._proxy and self._proxy.intercept_enabled)
                screen.update_intercept_label(intercept)
        except Exception as e:
            logger.debug("_update_proxy_screen_labels: %s", e)

    def action_open_settings(self) -> None:
        """Switch to the settings screen."""
        self.action_switch_module("settings")

    def action_about(self) -> None:
        self.notify("PenTool — Faster. Smarter. Better.", timeout=3)

    def action_toggle_theme(self) -> None:
        self.run_worker(self.run_action("toggle_dark"), exclusive=False)

    #: Global hotkeys whose implementation lives on the *active module screen*.
    #: The entries are declared once in `hotkeys/defaults.py` and shown in the
    #: footer everywhere, but the binding owner is the App — without a forwarder
    #: the key did nothing at all (BUG-33: Ctrl+F "search does not work").
    def action_toggle_search(self) -> None:
        """Ctrl+F: open the active screen's search (Repeater: focused panel)."""
        self._forward_to_screen("toggle_search")

    def action_toggle_diff(self) -> None:
        """Ctrl+D: open the active screen's diff (Repeater: request/response)."""
        self._forward_to_screen("toggle_diff")

    def _forward_to_screen(self, action: str) -> None:
        """Run *action* on the nearest widget in the focus chain that implements it.

        The module screens are widgets inside the app's single Textual screen, so
        `self.screen` is not the Repeater/Proxy screen; the focus chain (focused
        TextArea → panel → tab body → module screen) is what actually knows it.
        """
        node = self.focused
        while node is not None:
            handler = getattr(node, f"action_{action}", None)
            if callable(handler):
                handler()
                return
            node = getattr(node, "parent", None)
        logger.debug("app: action %s is not implemented by the focused widget", action)

    def action_new_project(self) -> None:
        self._pm.new_project()

    def action_open_project(self) -> None:
        self._pm.open_project()

    def action_save_project(self) -> None:
        self._pm.save_project()

    def action_save_project_json(self) -> None:
        self._pm.save_project_json()

    def action_open_project_json(self) -> None:
        self._pm.open_project_json()

    def _switch_project_db(self, path: str, is_new: bool = False) -> None:
        self._pm.switch_project_db(path, is_new)

    def _update_project_name(self, path: str, saved: bool = True) -> None:
        self._pm.update_project_name(path, saved)

    # ── EventBus handlers ──────────────────────────────────────────────────────
    # All handlers are called from the main event loop (via emit or
    # emit_threadsafe → call_soon_threadsafe), so query_one is safe.

    #: How often recon findings are batched into the Dashboard feed.
    _RECON_FEED_INTERVAL = 0.5

    def _on_bus_recon_discovered(self, event: ReconDiscovered) -> None:
        """A recon-discovered endpoint → Target shows it, Dashboard reports it.

        The site map row is already written by the publisher (the PRO runner), so this
        handler is UI only. A finding is *not* a project switch: marking Target stale
        here made the next open run the deferred project reload (for a project created
        in this session — `reset_for_new_project`) and wipe the live SiteMap, so the
        tree stayed empty exactly while Recon was finding things. The screen loads its
        map when it mounts and repaints from memory when it is already open.
        """
        # Target may be open right now: the row is already in the shared SiteMap,
        # so the tree only needs a repaint (debounced — a run finds hundreds of
        # endpoints per minute, and rebuilding the tree per endpoint stuttered).
        self._schedule_target_refresh()
        self._recon_feed_pending.append(f"🧭 Recon found {event.method} {event.host}{event.path}")
        if self._recon_feed_timer is None:
            self._recon_feed_timer = self.set_timer(self._RECON_FEED_INTERVAL, self._flush_recon_feed)

    #: How often a mounted Target tree may be rebuilt while Recon is working.
    _TARGET_REFRESH_INTERVAL = 0.4

    def _schedule_target_refresh(self) -> None:
        """Repaint the Target tree for a recon find, at most once per interval."""
        if getattr(self, "_target_refresh_timer", None) is not None:
            return
        try:
            self._target_refresh_timer = self.set_timer(self._TARGET_REFRESH_INTERVAL, self._refresh_target_tree)
        except Exception:
            logger.debug("bus: Target refresh timer not scheduled", exc_info=True)

    def _refresh_target_tree(self) -> None:
        """Rebuild the mounted Target tree from the shared, live SiteMap."""
        self._target_refresh_timer = None
        try:
            target = self.module_screen("target")
        except Exception:
            target = None
        if target is None:
            return
        ready = getattr(target, "_sitemap_ready", None)
        if ready is not None and not getattr(ready, "is_set", lambda: True)():
            # The first read is still running; it builds the tree itself.
            return
        try:
            target.call_after_refresh(target._refresh_tree)
        except Exception:
            logger.debug("bus: Target tree not repainted", exc_info=True)

    def _flush_recon_feed(self) -> None:
        """Write the buffered recon findings to the Dashboard feed, bounded."""
        self._recon_feed_timer = None
        lines, self._recon_feed_pending = self._recon_feed_pending, []
        if not lines:
            return
        try:
            dashboard = self.require_module_screen("dashboard")
        except Exception as exc:  # noqa: BLE001  # logging-ok: UI courtesy, the tree is the data
            # The feed line is a courtesy: the tree is the data, and it is already
            # updated. Losing the line is worth a debug entry, not a warning.
            logger.debug("bus: recon findings not shown on Dashboard: %s", exc)
            return
        visible = lines[:20]
        for line in visible:
            dashboard.log_activity(line, level="info")
        if len(lines) > len(visible):
            dashboard.log_activity(f"🧭 …and {len(lines) - len(visible)} more recon findings", level="info")

    def _on_bus_finding_discovered(self, event: FindingDiscovered) -> None:
        """Finding from active or passive scanner → Dashboard."""
        try:
            dashboard = self.require_module_screen("dashboard")
            dashboard.add_finding(event.finding)
        except Exception as exc:
            # Dashboard is always there, so a refusal here is not "not built yet"
            # but a real loss: the finding never reached the feed.
            logger.debug("bus: finding not shown on Dashboard: %s", exc)

    def _on_bus_scan_started(self, event: ScanStarted) -> None:
        """Scan started → update status on Dashboard."""
        try:
            dashboard = self.require_module_screen("dashboard")
            dashboard.update_scan_status(True, 0)
        except Exception as exc:
            logger.debug("bus: scan-started status not shown: %s", exc)

    def _on_bus_scan_finished(self, event: ScanFinished) -> None:
        """Scan finished → reset status on Dashboard."""
        try:
            dashboard = self.require_module_screen("dashboard")
            dashboard.update_scan_status(False, 100)
        except Exception as exc:
            # The scan is over while the indicator keeps running — the most
            # noticeable symptom of this class of bugs.
            logger.debug("bus: scan-finished status not shown: %s", exc)

    def _on_bus_scan_progress(self, event: ScanProgressEvent) -> None:
        """Scan progress → Dashboard (optional, for live updates)."""
        # Not used yet — Dashboard updates via ScanStarted/ScanFinished.

    def _on_bus_passive_toggled(self, event: PassiveScanToggled) -> None:
        """Passive scan enabled/disabled — update LED on Dashboard."""
        try:
            dashboard = self.require_module_screen("dashboard")
            dashboard.update_passive_status(event.enabled)
        except Exception as exc:
            logger.debug("bus: passive LED not updated: %s", exc)

    async def _on_exit_app(self) -> None:
        """Log exit reason (Textual run() returns silently on non-action_quit exits)."""
        import asyncio
        import traceback

        try:
            quitting = bool(getattr(self, "_is_quitting", False))
            screen = getattr(self, "screen", None)
            screen_id = getattr(screen, "id", None) if screen is not None else None
            task = asyncio.current_task()
            logger.info(
                "APP: run() exiting — quitting=%s active_screen=%r current_task=%r app_running=%s",
                quitting,
                screen_id,
                task.get_name() if task else None,
                getattr(self, "is_running", False),
            )
            logger.info("APP: exit stack:\n%s", "".join(traceback.format_stack()))
        except Exception as exc:
            # The exit diagnostics themselves can fail (the screen is already gone) —
            # that is no reason to crash on exit, but a reason to leave a trace.
            logger.debug("APP: exit diagnostics failed: %s", exc)
        # Config is a process-wide singleton: an observer left behind keeps this
        # App (and its whole widget tree) alive for the life of the process and
        # fires on a torn-down app on the next launch (REPORT F-046).
        try:
            self._cfg.remove_observer(self._cfg_observer_cb)
        except Exception as exc:
            # This very failure is what leaves the F-046 leak: the next launch
            # gets an observer from a dead App.
            logger.debug("APP: config observer not removed on exit: %s", exc)
        await super()._on_exit_app()

    async def _close_all_storages(self) -> None:
        """Close all persistent SQLite connections and stop background workers.

        Called from action_quit() — consolidates the per-storage cleanup that
        used to be inline (4 repeated try/except/log blocks).
        """
        # ProxyService (HttpStorage)
        try:
            if self._proxy_service is not None:
                await self._proxy_service.close()
                logger.info("APP: HttpStorage closed on quit")
        except Exception as e:
            logger.warning("APP: HttpStorage close error on quit: %s", e)

        # Per-screen storages. Every mounted screen that owns a database handle
        # implements `close_storage()` (contract: ProjectReloadable); this loop knows
        # nothing about screen internals, so adding a storage cannot be forgotten here.
        for module in module_catalog.CATALOG:
            screen = self.module_screen(module.id)
            if screen is None:
                continue
            cancel = getattr(screen, "_cancel_save_workers", None)
            if callable(cancel):
                cancel()
            close_storage = getattr(screen, "close_storage", None)
            if not callable(close_storage):
                continue
            try:
                await close_storage()
                logger.info("APP: %s storage closed on quit", module.label)
            except Exception:
                # Not fatal: the process exits right after, but if the hard exit is ever
                # removed this trace is the only way to see a handle leak.
                logger.warning("APP: %s storage close error on quit", module.label, exc_info=True)

        # Spider CPU pool
        # Spider CPU pool
        try:
            from pentool.api.spider_api import shutdown_spider_pool

            shutdown_spider_pool()
        except Exception as exc:
            # The pool was not shut down — the process terminates below via
            # os._exit, so this is safe; but if the hard exit is ever removed,
            # the trace will be needed.
            logger.debug("APP: spider pool not shut down: %s", exc)

        # AI MCP server
        try:
            from pentool.services.ai.factory import stop_ai

            await stop_ai()
        except Exception as exc:
            # An MCP process that outlived the TUI stays an orphan on the port.
            logger.debug("APP: AI MCP server not stopped: %s", exc)

    async def action_quit(self) -> None:
        # Deliberate quit underway — _on_exit_app logs it as such instead of as
        # an unexplained teardown.
        self._is_quitting = True
        # Unsubscribe from EventBus before exiting
        try:
            bus = get_event_bus()
            bus.unsubscribe_all(self._on_bus_finding_discovered)
            bus.unsubscribe_all(self._on_bus_scan_started)
            bus.unsubscribe_all(self._on_bus_scan_finished)
            bus.unsubscribe_all(self._on_bus_scan_progress)
            bus.unsubscribe_all(self._on_bus_passive_toggled)
            bus.unsubscribe_all(self._on_bus_proxy_captured)
            bus.unsubscribe_all(self._on_bus_proxy_completed)
            bus.unsubscribe_all(self._on_bus_recon_discovered)
        except Exception:
            # Not unsubscribed — the dead App keeps receiving bus events. The
            # process is force-terminated anyway, but a full trace is still needed:
            # a single line cannot show which of the subscriptions survived.
            logger.exception("APP: EventBus unsubscribe on quit failed")
        # Stop proxy — reuse the same robust path as manual stop, but the
        # async variant so Ctrl+Q does NOT freeze the TUI renderer, and with
        # short grace windows (proxy.stop cancels tasks fast; the 8080 port is
        # released by the process exit anyway). Shutdown now takes ~1-2s even
        # with a busy proxy instead of the old ~11s (6s stop + 5s join).
        if self._proxy and self._proxy.is_running:
            await self._stop_proxy_async()
        # Close all storages in one consolidated call
        await self._close_all_storages()
        self.exit()
        # Force-terminate the process — kills non-daemon threads
        # (jemalloc_bg_thd from pyarrow) that would otherwise block exit.
        # call_later gives Textual ~100ms for final screen cleanup.
        try:
            loop = asyncio.get_running_loop()
            loop.call_later(0.1, os._exit, 0)
        except RuntimeError:
            os._exit(0)
