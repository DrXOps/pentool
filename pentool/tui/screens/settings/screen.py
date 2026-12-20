"""Application settings screen."""

from __future__ import annotations

from enum import Enum
from pathlib import Path

from textual import on
from textual.app import ComposeResult, InvalidThemeError
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.timer import Timer
from textual.widgets import Button, Input, Static, Switch, TabbedContent, TabPane

from pentool.core.error_guard import err
from pentool.core.logging import get_logger
from pentool.services.custom_header import CustomHeader
from pentool.services.custom_header import read as read_custom_header
from pentool.services.custom_header import save as save_custom_header
from pentool.services.custom_header import validate as validate_custom_header
from pentool.tui.markup import esc
from pentool.tui.mixins.clipboard_paste import ClipboardPasteMixin
from pentool.tui.screens.module_screen import ModuleScreen
from pentool.tui.screens.settings.fields import (
    INTERFACE,
    NETWORK,
    PRIVACY,
    PROJECT,
    PROXY,
    apply_section,
    collect_changes,
    render_rows,
)
from pentool.tui.screens.settings.hotkeys import HotkeySettingsScreen
from pentool.tui.widgets.nice_checkbox import NiceCheckbox as Checkbox
from pentool.tui.widgets.option_cycler import OptionCycler
from pentool.tui.widgets.paste_button import PasteButton
from pentool.tui.widgets.static_tabs import remember_tab, remembered_pane
from pentool.tui.widgets.toolbar_button import ToolbarButton

_CSS = (Path(__file__).parent / "screen.tcss").read_text(encoding="utf-8")

logger = get_logger(__name__)

#: Sub-tab ids in strip order — used for the memory key and the fallback.
SETTINGS_PANE_IDS: tuple[str, ...] = (
    "tab-interface",
    "tab-proxy",
    "tab-hotkeys",
    "tab-project",
    "tab-network",
    "tab-privacy",
    "tab-ai",
    "tab-license",
)


class UIMode(str, Enum):
    BASIC = "basic"
    ADVANCED = "advanced"


class SettingsScreen(ClipboardPasteMixin, ModuleScreen):
    """Settings dialog: Interface / Proxy / Hotkeys / Project.

    Mounted as a regular screen-widget; opened via ContentSwitcher.
    """

    DEFAULT_CSS = _CSS

    # Debounce timer for live theme preview — fires 150ms after last click
    _theme_debounce: Timer | None = None

    _THEMES = [
        ("Dark", "textual-dark"),
        ("Light", "textual-light"),
        ("Nord", "nord"),
        ("Dracula", "dracula"),
        ("Gruvbox", "gruvbox"),
        ("Tokyo Night", "tokyo-night"),
        ("Catppuccin", "catppuccin-mocha"),
        ("Solarized Dark", "solarized-dark"),
        ("Monokai", "monokai"),
    ]
    _MODES = [("Advanced", "advanced"), ("Basic", "basic")]
    # Panel icon set: font coverage differs (see ContentPanel.ICON_SETS)
    _PANEL_ICONS = [("Unicode", "unicode"), ("ASCII", "ascii"), ("Emoji", "emoji")]
    # Surface opacity: label is the percentage the user reads, value is the
    # config float (`ui_opacity`, clamped 0.5–1.0 by Config.load).
    _OPACITIES = [(f"{p}%", f"{p / 100:.2f}") for p in range(50, 105, 5)]
    # Terminal WINDOW transparency (terminal_opacity, clamped 0.3-1.0). Separate from
    # the surface blend above: this one asks the terminal emulator to make its window
    # translucent and says so when the terminal has no such API.
    _TERMINAL_OPACITIES = [(f"{p}%", f"{p / 100:.2f}") for p in range(40, 105, 10)]

    def compose(self) -> ComposeResult:
        from pentool.core.config import get_config

        settings_cfg = get_config()
        # Same memory as Utils: the pane you left is the pane you come back to.
        with TabbedContent(
            id="settings-tabs",
            initial=remembered_pane(self.app, "settings", SETTINGS_PANE_IDS),
        ):
            with TabPane("Interface", id="tab-interface"):
                with Vertical(classes="settings-pane"):
                    yield Static("Interface Settings", classes="section-title")
                    with Horizontal(classes="row"):
                        yield Static("Theme:", classes="row-label")
                        yield OptionCycler(self._THEMES, initial="dark", id="set-theme")
                    with Horizontal(classes="row"):
                        yield Static("UI Mode:", classes="row-label")
                        yield OptionCycler(self._MODES, initial="advanced", id="set-ui-mode")
                    with Horizontal(classes="row"):
                        yield Static("Opacity:", classes="row-label")
                        yield OptionCycler(self._OPACITIES, initial="0.85", id="set-ui-opacity")
                    with Horizontal(classes="row"):
                        yield Static("Window transparency:", classes="row-label")
                        yield OptionCycler(self._TERMINAL_OPACITIES, initial="1.00", id="set-terminal-opacity")
                    yield from render_rows(INTERFACE.fields, settings_cfg)
                    yield ToolbarButton("Save", "settings-save")

            with TabPane("Proxy", id="tab-proxy"):
                with Vertical(classes="settings-pane"):
                    yield Static("Proxy Settings", classes="section-title")
                    yield from render_rows(PROXY.fields, settings_cfg)
                    with Horizontal(classes="row"):
                        yield Static("CA certificate:", classes="row-label")
                        yield Button("Install CA cert", id="settings-open-ca")
                    yield ToolbarButton("Save", "settings-save-proxy")

            with TabPane("Hotkeys", id="tab-hotkeys"):
                yield HotkeySettingsScreen(id="hotkey-settings")

            with TabPane("Project", id="tab-project"):
                with Vertical(classes="settings-pane"):
                    yield Static("Project Settings", classes="section-title")
                    yield from render_rows(PROJECT.fields, settings_cfg)
                    yield ToolbarButton("Save", "settings-save-project")

            with TabPane("Network", id="tab-network"):
                with Vertical(classes="settings-pane"):
                    yield Static("Network / Scanner Settings", classes="section-title")
                    # The pane's own fields, then the collaborator URL, then the scan marker
                    # block. `tooltips_enabled`/`panel_icons` live in this section for saving
                    # but are composed by the Interface pane.
                    yield from render_rows(NETWORK.fields[:5], settings_cfg)
                    yield from render_rows(NETWORK.fields[5:6], settings_cfg)
                    # The OAST collaborator switch sits next to the manual URL override
                    # it replaces; the issued capture URL is read-only and shown on the
                    # Collab tab, not typed here.
                    yield from render_rows(NETWORK.fields[11:12], settings_cfg)
                    yield Static(
                        "When enabled, Pentool issues a capture URL for your licence and\n"
                        "the Scanner uses it in SSRF/RCE payloads. The URL and the\n"
                        "interactions table are on the Collab tab (L).",
                        classes="settings-hint",
                    )
                    yield Static("─" * 40, classes="license-sep")
                    yield from render_rows(NETWORK.fields[6:9], settings_cfg)
                    yield Static("─" * 40, classes="license-sep")
                    yield Static("Intruder payload prefix", classes="section-title")
                    yield from render_rows(NETWORK.fields[9:11], settings_cfg)
                    yield Static(
                        "When enabled, the prefix is prepended to the processed payload value\n"
                        "and highlighted in the response, with the view jumping to it.",
                        classes="settings-hint",
                    )
                    yield Static("─" * 40, classes="license-sep")
                    yield Static("Per-host request limit", classes="section-title")
                    # Project-scoped (project_settings), not a config.yaml key: the
                    # widgets are composed here and saved by `_save_host_limit_from_fields`.
                    with Horizontal(classes="row"):
                        yield Static("Limit requests:", classes="row-label")
                        yield Checkbox(
                            "Limit requests per second to each host (project-wide)",
                            value=False,
                            id="set-host-rps-enabled",
                        )
                    with Horizontal(classes="row"):
                        yield Static("Max req/s per host:", classes="row-label")
                        yield Input(placeholder="e.g. 5 or 0.5", id="set-host-rps", compact=True)
                    yield Static(
                        "Caps requests per second to each host for this project across\n"
                        "Scanner, Intruder, Recon and Spider. Manual Repeater sends and\n"
                        "proxied traffic are not limited. Leave the rate empty or the\n"
                        "limit off for unlimited scanning. The Scanner tab's own Max req/s\n"
                        "caps a single run on top of this and cannot raise it.",
                        classes="settings-hint",
                    )
                    yield ToolbarButton("Save", "settings-save-network")

            with TabPane("Privacy", id="tab-privacy"):
                with Vertical(classes="settings-pane"):
                    yield Static("Privacy & Updates", classes="section-title")
                    yield from render_rows(PRIVACY.fields[:1], settings_cfg)
                    yield Static(
                        "Crash reports contain only the error type and stack trace.\n"
                        "No URLs, IPs, tokens, or personal data are included.",
                        classes="settings-hint",
                    )
                    yield Static("─" * 40, classes="license-sep")
                    yield from render_rows(PRIVACY.fields[1:2], settings_cfg)
                    yield Static(
                        "Checks GitHub releases for a newer version on startup.\n"
                        "Run `pentool update` to install an available update.",
                        classes="settings-hint",
                    )
                    yield Static("─" * 40, classes="license-sep")
                    yield from render_rows(PRIVACY.fields[2:], settings_cfg)
                    yield Static(
                        "When enabled: sending a request to Repeater, starting a crawl\n"
                        "or a scan will automatically add the target host to scope\n"
                        "and trigger tech detection. Disabled by default.",
                        classes="settings-hint",
                    )
                    yield ToolbarButton("Save", "settings-save-privacy")

            with TabPane("AI", id="tab-ai"):
                with Vertical(classes="settings-pane"):
                    yield Static("AI Assistant", classes="section-title")
                    with Horizontal(classes="row"):
                        yield Static("AI Assistant:", classes="row-label")
                        yield Switch(id="set-ai-enabled", value=False)
                    yield Static(
                        "AI can help with scanning: picking checks, bypassing WAF, "
                        "searching for non-obvious endpoints.\n"
                        "Requires an installed LLM model. The MCP server is started "
                        "separately from the Dashboard or `pentool ai start`.",
                        classes="settings-hint",
                    )
                    yield Static("─" * 40, classes="license-sep")
                    with Horizontal(classes="row"):
                        yield Static("MCP port:", classes="row-label")
                        yield Input(placeholder="0 = stdio", id="set-ai-mcp-port", compact=True)
                    with Horizontal(classes="row"):
                        yield Static("Model:", classes="row-label")
                        yield Input(id="set-ai-model-path", compact=True)
                    yield Static(
                        "Path to the model's GGUF file. If empty, ~/.pentool/ai/models/ is used.",
                        classes="settings-hint",
                    )
                    # Commit 0f563b3 dropped this button when the enabled switch
                    # became live-saving, but _save_ai_settings() stayed behind
                    # the selector: MCP port and model path loaded from config
                    # and could never be written back. Same shape as the
                    # Intruder buttons lost in cb11bfd (test_on_selectors_resolve).
                    yield ToolbarButton("Save", "settings-save-ai")

            with TabPane("License", id="tab-license"):
                with Vertical(classes="settings-pane"):
                    yield Static("License", classes="section-title")
                    with Horizontal(classes="row"):
                        yield Static("Status:", classes="row-label")
                        yield Static("● FREE", id="license-status", classes="license-status-free")
                    with Horizontal(classes="row"):
                        yield Static("Plan:", classes="row-label")
                        yield Static("Free", id="license-plan")
                    with Horizontal(classes="row"):
                        yield Static("Expires:", classes="row-label")
                        yield Static("—", id="license-expires")
                    with Horizontal(classes="row"):
                        yield Static("Machine ID:", classes="row-label")
                        yield Static("", id="license-machine-id", classes="license-mono")
                    yield Static("─" * 40, classes="license-sep")
                    with Horizontal(classes="row"):
                        yield Static("License Key:", classes="row-label")
                        yield Input(
                            placeholder="XXXX-XXXX-XXXX-XXXX",
                            id="license-key-input",
                            compact=True,
                        )
                        yield PasteButton("license-key-input")
                    with Horizontal(classes="license-buttons-row"):
                        yield ToolbarButton("Activate", "btn-license-activate")
                        yield ToolbarButton("Deactivate", "btn-license-deactivate")
                    with Horizontal(classes="license-buttons-row"):
                        # The trial is issued by the licence server (one per machine) and
                        # needs no key, so it gets its own button instead of a command
                        # nobody has.
                        yield ToolbarButton("Start 14-day trial", "btn-license-trial")
                    yield Static("", id="license-error", classes="license-error")
                    yield Static("─" * 40, classes="license-sep")
                    yield Static("Features:", classes="license-features-title")
                    yield Static("", id="license-features")
                    yield Static(
                        "Buy PRO: https://pentool.pro/pricing.html",
                        id="license-buy-link",
                        classes="license-buy",
                    )

    @on(TabbedContent.TabActivated, "#settings-tabs")
    def _remember_active_pane(self, event: TabbedContent.TabActivated) -> None:
        """Remember which settings pane the user is on (restored on the next run)."""
        tab_id = getattr(getattr(event, "tab", None), "id", "") or ""
        tab_id = tab_id.removeprefix("--content-tab-")
        if tab_id in SETTINGS_PANE_IDS:
            remember_tab(self.app, "settings", tab_id)

    def on_mount(self) -> None:
        self._load_current_config()
        self._refresh_license_ui()
        # The custom request header and the per-host request limit are
        # project-scoped (not global config keys): the config prefill above only
        # knows the legacy global marker value, so the project's own stored values
        # are applied right after it.
        self.run_worker(
            self._load_project_scoped_settings(),
            exclusive=False,
            thread=False,
            group="settings-custom-header",
        )

    async def _load_project_scoped_settings(self, db_path: str | None = None) -> None:
        """Fill the project-scoped fields (custom header + per-host limit)."""
        await self._load_custom_header_fields(db_path)
        await self._load_host_limit_fields(db_path)

    async def _load_host_limit_fields(self, db_path: str | None = None) -> None:
        """Mirror the project's per-host request limit into its two widgets."""
        try:
            from pentool.services.host_limit import read as read_host_limit

            limit = await read_host_limit(db_path or self._get_db_path())
        except Exception:
            logger.warning("settings: host request limit not read", exc_info=True)
            return
        try:
            self.query_one("#set-host-rps-enabled", Checkbox).value = limit.enabled
            rate = f"{limit.requests_per_second:g}" if limit.requests_per_second > 0 else ""
            self.query_one("#set-host-rps", Input).value = rate
        except NoMatches as exc:
            logger.debug("settings: host request limit widgets not mounted: %s", exc)

    async def _save_host_limit_async(self, db_path: str, limit) -> None:
        from pentool.services.host_limit import save as save_host_limit

        try:
            await save_host_limit(db_path, limit)
            self.notify_user("Per-host request limit saved for this project", timeout=2)
        except Exception as exc:
            logger.warning("settings: host request limit not saved", exc_info=True)
            self.notify_user(f"Per-host limit save failed: {exc}", severity="error", timeout=4)

    def _save_host_limit_from_fields(self) -> None:
        """Persist the per-host request limit widgets to the open project's DB."""
        try:
            enabled = bool(self.query_one("#set-host-rps-enabled", Checkbox).value)
            raw = self.query_one("#set-host-rps", Input).value.strip()
        except NoMatches as exc:
            logger.debug("settings: host request limit widgets not mounted: %s", exc)
            return
        db_path = self._get_db_path()
        if not db_path:
            self.notify_user(
                "Open or create a project first: the request limit is stored per project",
                severity="warning",
                timeout=4,
            )
            return
        from pentool.services.host_limit import HostRateLimit
        from pentool.services.host_limit import validate as validate_host_limit

        rate = 0.0
        if raw:
            try:
                rate = float(raw.replace(",", "."))
            except ValueError:
                self.notify_user(f"Per-host limit: {raw!r} is not a number", severity="warning", timeout=4)
                return
        if enabled:
            problem = validate_host_limit(rate)
            if problem:
                self.notify_user(f"Per-host limit: {problem}", severity="warning", timeout=4)
                return
        limit = HostRateLimit(enabled=enabled, requests_per_second=rate)
        self.run_worker(
            self._save_host_limit_async(db_path, limit),
            exclusive=False,
            thread=False,
            group="settings-custom-header",
        )

    async def _load_custom_header_fields(self, db_path: str | None = None) -> None:
        """Mirror the project's custom header into its three Settings widgets."""
        try:
            from pentool.core.config import get_config

            header = await read_custom_header(db_path or self._get_db_path(), config=get_config())
        except Exception:
            logger.warning("settings: custom header not read", exc_info=True)
            return
        try:
            self.query_one("#set-scan-marker-enabled", Checkbox).value = header.enabled
            self.query_one("#set-scan-marker-name", Input).value = header.name
            self.query_one("#set-scan-marker-value", Input).value = header.value
        except NoMatches as exc:
            logger.debug("settings: custom header widgets not mounted: %s", exc)

    async def _save_custom_header_async(self, db_path: str, header: CustomHeader) -> None:
        try:
            await save_custom_header(db_path, header)
            sync = getattr(self.app, "sync_custom_headers", None)
            if callable(sync):
                sync()
            self.notify_user("Custom header saved for this project", timeout=2)
        except Exception as exc:
            # The header is still not persisted for this project: the user must
            # see it and the traceback must be in the log.
            logger.warning("settings: custom header not saved", exc_info=True)
            self.notify_user(f"Custom header save failed: {exc}", severity="error", timeout=4)

    def _save_custom_header_from_fields(self) -> None:
        """Persist the three custom-header widgets to the open project's DB."""
        try:
            enabled = bool(self.query_one("#set-scan-marker-enabled", Checkbox).value)
            name = self.query_one("#set-scan-marker-name", Input).value.strip()
            value = self.query_one("#set-scan-marker-value", Input).value
        except NoMatches as exc:
            logger.debug("settings: custom header widgets not mounted: %s", exc)
            return
        if enabled:
            problem = validate_custom_header(name, value)
            if problem:
                self.notify_user(f"Custom header: {problem}", severity="warning", timeout=4)
                return
        db_path = self._get_db_path()
        if not db_path:
            self.notify_user(
                "Open or create a project first: the custom header is stored per project",
                severity="warning",
                timeout=4,
            )
            return
        header = CustomHeader(enabled=enabled, name=name, value=value)
        self.run_worker(
            self._save_custom_header_async(db_path, header),
            exclusive=False,
            thread=False,
            group="settings-custom-header",
        )

    async def reload_from_project(self, db_path: str) -> None:
        """New project opened: show its own header and limit, not the previous ones."""
        await self._load_project_scoped_settings(db_path)

    async def reset_for_new_project(self) -> None:
        """A brand-new project starts with its own (default) project-scoped settings."""
        await self._load_project_scoped_settings(self._get_db_path())

    async def close_storage(self) -> None:
        """Settings owns no persistent DB handle — nothing to close."""
        return None

    def _load_current_config(self) -> None:
        """Prefill every pane from the config, through the section specs.

        Hand-written queries assumed widget types and broke silently when they changed
        (`NumberField` became an int field; checkboxes became `NiceCheckbox`): `WrongType`
        aborted the block and the remaining fields kept the previous values. The specs know
        both the id and the type, so they do the prefill.
        """
        from pentool.core.config import get_config

        cfg = get_config()
        for section in (PROXY, PROJECT, NETWORK, INTERFACE, PRIVACY):
            missing = apply_section(self, section, cfg)
            if missing:
                # The widget ids are built from the specs, so a miss here means the pane
                # was not composed — say which, instead of an empty field in a form that
                # looks filled.
                logger.warning("settings: %s not prefilled: %s", section.name, ", ".join(missing))
        try:
            from pentool.core.config import get_config

            cfg = get_config()
            saved_theme = getattr(cfg, "theme", "textual-dark")
            cycler = self.query_one("#set-theme", OptionCycler)
            # Set OptionCycler to the saved theme value
            for label, val in self._THEMES:
                if val == saved_theme:
                    cycler.set_value(val)
                    break
            self.query_one("#set-tooltips", Checkbox).value = getattr(cfg, "tooltips_enabled", True)
            icons_val = getattr(cfg, "panel_icons", "unicode") or "unicode"
            icons_cycler = self.query_one("#set-panel-icons", OptionCycler)
            for _label, val in self._PANEL_ICONS:
                if val == icons_val:
                    icons_cycler.set_value(val)
                    break
            # Opacity: the config float (0.85) is the cycler's value, the label is "85%".
            opacity_val = f"{float(getattr(cfg, 'ui_opacity', 0.85)):.2f}"
            self.query_one("#set-ui-opacity", OptionCycler).set_value(opacity_val)
            self.query_one("#set-terminal-opacity", OptionCycler).set_value(f"{float(getattr(cfg, 'terminal_opacity', 1.0)):.2f}")
        except Exception:
            # The cycler stays on the first theme in the list while the saved theme
            # is a different one; without this log it looks like the setting reset itself.
            logger.warning("settings: theme cycler not prefilled", exc_info=True)

        # ── AI settings load ────────────────────────────────────────────────────────────
        try:
            from pentool.core.config import get_config

            cfg = get_config()
            self.query_one("#set-ai-enabled", Switch).value = getattr(cfg, "ai_enabled", False)
            self.query_one("#set-ai-mcp-port", Input).value = str(getattr(cfg, "ai_mcp_port", 0) or 0)
            model_path = getattr(cfg, "ai_mcp_model_path", "") or ""
            if model_path:
                self.query_one("#set-ai-model-path", Input).value = model_path
        except Exception:
            logger.warning("settings: AI fields not prefilled", exc_info=True)

    # ── License UI ─────────────────────────────────────────────────────────────

    def _refresh_license_ui(self) -> None:
        try:
            from pentool.core.license import get_machine_id, get_session_license

            info = get_session_license()
            mid = get_machine_id()

            # Status
            status_w = self.query_one("#license-status", Static)
            plan_w = self.query_one("#license-plan", Static)
            exp_w = self.query_one("#license-expires", Static)
            mid_w = self.query_one("#license-machine-id", Static)
            feat_w = self.query_one("#license-features", Static)
            err_w = self.query_one("#license-error", Static)

            if info.valid and info.plan != "free":
                status_w.update("● PRO")
                status_w.remove_class("license-status-free")
                status_w.add_class("license-status-pro")
                plan_w.update(esc(info.plan.upper()))
                exp_w.update(esc(info.expires_text))
                feat_w.update("\n".join(f"  ✓ {esc(f)}" for f in info.features) if info.features else "  (none)")
            else:
                status_w.update("● FREE")
                status_w.remove_class("license-status-pro")
                status_w.add_class("license-status-free")
                plan_w.update("Free")
                exp_w.update("—")
                feat_w.update("  (activate PRO to unlock additional features)")

            mid_w.update(mid[:16] + "…" if len(mid) > 16 else mid)

            if info.error:
                err_w.update(f"[red]{esc(info.error)}[/red]")
                err_w.add_class("visible")
            else:
                err_w.update("")
                err_w.remove_class("visible")

            # Pre-fill key input if cached
            if info.license_key:
                try:
                    inp = self.query_one("#license-key-input", Input)
                    if not inp.value:
                        inp.value = info.license_key
                except NoMatches:
                    # The field simply stays empty — the user will have to
                    # re-enter the key; nothing is lost, but it is still not normal.
                    logger.warning("settings: license key not prefilled", exc_info=True)
        except Exception:
            # The license panel keeps the state built in compose —
            # that is, it shows "FREE" regardless of what is on disk.
            logger.warning("settings: license panel not refreshed", exc_info=True)

    @on(ToolbarButton.Pressed, "#settings-save")
    def on_btn_settings_save(self, _: ToolbarButton.Pressed) -> None:
        self._save_interface_settings()

    @on(ToolbarButton.Pressed, "#settings-save-proxy")
    def on_btn_settings_save_proxy(self, _: ToolbarButton.Pressed) -> None:
        self._save_proxy_settings()

    @on(ToolbarButton.Pressed, "#settings-save-project")
    def on_btn_settings_save_project(self, _: ToolbarButton.Pressed) -> None:
        self._save_project_settings()

    @on(ToolbarButton.Pressed, "#settings-save-network")
    def on_btn_settings_save_network(self, _: ToolbarButton.Pressed) -> None:
        self._save_network_settings()

    @on(ToolbarButton.Pressed, "#settings-save-privacy")
    def on_btn_settings_save_privacy(self, _: ToolbarButton.Pressed) -> None:
        self._save_privacy_settings()

    @on(ToolbarButton.Pressed, "#settings-save-ai")
    def on_btn_settings_save_ai(self, _: ToolbarButton.Pressed) -> None:
        self._save_ai_settings()

    @on(ToolbarButton.Pressed, "#btn-license-activate")
    def on_btn_license_activate(self, _: ToolbarButton.Pressed) -> None:
        self._do_activate_license()

    @on(ToolbarButton.Pressed, "#btn-license-deactivate")
    def on_btn_license_deactivate(self, _: ToolbarButton.Pressed) -> None:
        self._do_deactivate_license()

    @on(ToolbarButton.Pressed, "#btn-license-trial")
    def on_btn_license_trial(self, _: ToolbarButton.Pressed) -> None:
        self._do_start_trial()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "settings-open-ca":
            self._open_ca_cert()

    def on_option_cycler_changed(self, event: OptionCycler.Changed) -> None:
        # Determine the event source via event.control (returns the OptionCycler)
        try:
            widget = event.control
            wid = widget.id if widget else None
        except Exception:
            # Without an id no branch fires at all — that is, theme and UI-mode
            # switching silently stop being applied. `event.control` is a Textual
            # property, so only the framework itself can fail there; the full
            # reason must therefore be kept.
            logger.exception("settings: cycler event source unknown")
            wid = None

        if wid == "set-theme":
            # Debounced live preview — does NOT save to config until Save is clicked.
            self._apply_theme_debounced(event.value)
        elif wid == "set-ui-mode":
            try:
                self._apply_ui_mode(UIMode(event.value))
            except ValueError as exc:
                # A value from the list that is absent from UIMode: the mode stays
                # as before. Silently, this looks like the switch does not work.
                logger.debug("settings: UI mode %r not applied: %s", event.value, exc)

    def _apply_theme_debounced(self, theme: str) -> None:
        """Schedule a theme preview after a short debounce (150 ms).

        Cancels any pending timer so rapid OptionCycler clicks do not fire
        refresh_css() on every click — only after the user settles on a value.
        """
        if self._theme_debounce is not None:
            try:
                self._theme_debounce.stop()
            except Exception:
                # The timer has already fired — there is nothing to stop. The
                # reference is reset below anyway, so a trace here is enough.
                logger.warning("settings: theme debounce timer already gone", exc_info=True)
            self._theme_debounce = None
        # set_timer fires once after the delay
        self._theme_debounce = self.set_timer(0.15, lambda: self._do_apply_theme(theme))

    def _do_apply_theme(self, theme: str) -> None:
        """Actually set app.theme — called after the debounce delay fires.

        Does NOT save to config; saving happens only when the user clicks Save
        so that we don't spam sync file-IO on every click.
        """
        self._theme_debounce = None
        try:
            # Guard: skip if Textual already has this theme (avoids double refresh_css).
            if getattr(self.app, "theme", None) != theme:
                self.app.theme = theme  # type: ignore[attr-defined]
        except Exception as exc:
            # The user clicked a theme and expects a preview; a Textual refusal
            # to accept the theme name is otherwise not visible at all.
            logger.debug("settings: theme preview %r not applied: %s", theme, exc)

    def _apply_theme(self, theme: str) -> None:
        """Apply theme immediately (no debounce) and persist to config via async worker.

        Called only from _save_interface_settings (the Save button), so it is
        safe to do both the Textual theme switch and the config write here.
        """
        try:
            if getattr(self.app, "theme", None) != theme:
                self.app.theme = theme  # type: ignore[attr-defined]
        except InvalidThemeError as exc:
            # Save has already written the theme to config — so the file and the screen diverge.
            logger.debug("settings: theme %r not applied on save: %s", theme, exc)
        # Persist in a thread worker so yaml.dump + file.write don't block the event loop.
        self.run_worker(self._async_save_theme(theme), exclusive=False, thread=False)

    async def _async_save_theme(self, theme: str) -> None:
        """Write the theme to config on a thread so disk IO doesn't stall the UI."""
        import asyncio

        loop = asyncio.get_running_loop()
        try:
            from pentool.core.config import get_config

            def _save() -> None:
                get_config().update(theme=theme)
                get_config().save()

            await loop.run_in_executor(None, _save)
        except Exception as exc:
            # The theme is applied on screen but never reached config.yaml — after a
            # restart the old one comes back. The user will not see this.
            logger.warning("settings: theme %r not saved to disk: %s", theme, exc)

    def _save_interface_settings(self) -> None:
        """Apply theme and UI mode, then persist to config asynchronously."""
        # Apply theme (immediate + async save)
        try:
            theme_val = self.query_one("#set-theme", OptionCycler).value
            self._apply_theme(theme_val)
        except NoMatches:
            # "applied" is shown below anyway — so this log is the only
            # place showing that not everything was applied. The theme field is missing from the tree.
            logger.warning("settings: theme not read on save", exc_info=True)
        except Exception:
            # The field exists, but the theme was not applied: config saved, screen not.
            logger.exception("settings: theme not applied on save")

        # Apply UI mode (no config write needed — ModuleTabs handles it)
        try:
            mode_val = self.query_one("#set-ui-mode", OptionCycler).value
            self._apply_ui_mode(UIMode(mode_val))
        except NoMatches:
            logger.warning("settings: UI mode selector not found on save", exc_info=True)
        except ValueError as exc:
            # The mode field holds a value outside UIMode — tabs stay as before,
            # even though "applied" has already been shown.
            logger.debug("settings: UI mode %r not applied on save: %s", mode_val, exc)

        # The pane's own collectable fields (tooltips, icon set) go through the shared save
        # path; theme/UI mode were applied above (the theme is persisted by `_apply_theme`).
        changes = collect_changes(self, INTERFACE)
        # Opacity is not a FieldSpec (it is a cycler whose value is a float string);
        # read it here so the save still carries it. The live app redraws through
        # ConfigChanged → PentoolApp.on_config_changed → apply_ui_opacity().
        try:
            val: float | None = float(self.query_one("#set-ui-opacity", OptionCycler).value)
        except Exception:
            logger.warning("settings: opacity not read on save", exc_info=True)
            val = None
        if val is not None:
            changes["ui_opacity"] = val
        try:
            tval: float | None = float(self.query_one("#set-terminal-opacity", OptionCycler).value)
        except Exception:
            logger.warning("settings: terminal opacity not read on save", exc_info=True)
            tval = None
        if tval is not None:
            changes["terminal_opacity"] = tval
        self._save_settings(changes, "Interface settings applied")

    def _apply_ui_mode(self, mode: UIMode) -> None:
        """Show/hide tabs depending on the complexity mode."""
        try:
            from pentool.tui.widgets.module_tabs import ModuleTabs

            tabs_widget = self.app.query_one(ModuleTabs)  # type: ignore[attr-defined]
            tabs_widget.set_mode(mode.value)
        except NoMatches as exc:
            # The tab set stays as before: the user picked Advanced, yet the tabs
            # never appeared — "the switch does not work". The tabs are missing
            # from the tree (the app is still composing or already tearing down).
            logger.debug("settings: module tabs mode %r not applied: %s", mode.value, exc)

    async def _async_save_config(self, changes: dict, notify_msg: str) -> None:
        """Apply *changes* to config and flush to disk in an executor thread.

        Using run_in_executor keeps yaml.dump + file.write off the event loop so
        the UI stays responsive during saves.
        """
        import asyncio

        try:
            from pentool.core.config import get_config

            cfg = get_config()
            loop = asyncio.get_running_loop()

            def _do_save() -> None:
                if changes:
                    cfg.update(**changes)
                cfg.save()

            await loop.run_in_executor(None, _do_save)
            self.notify_user(notify_msg, timeout=2)  # type: ignore[attr-defined]
        except Exception as e:
            err(e, "Save failed", self)

    # ── Generic settings save helper ──────────────────────────────────────────

    def _save_settings(self, changes: dict, msg: str) -> None:
        """Fire an async save worker with *changes* and *msg*.

        Shared by the per-section save methods to eliminate the 5× clone of the
        try/cfg/run_worker pattern.
        """
        if not changes:
            return
        self.run_worker(
            self._async_save_config(changes, msg),
            exclusive=False,
            thread=False,
        )

    def _collect_proxy_changes(self) -> dict:
        from pentool.tui.screens.settings.fields import PROXY, collect_changes

        return collect_changes(self, PROXY)

    def _save_proxy_settings(self) -> None:
        try:
            self._save_settings(self._collect_proxy_changes(), "Proxy settings saved (restart proxy to apply)")
        except Exception as e:
            err(e, "Save failed", self)

    def _save_project_settings(self) -> None:
        try:
            from pentool.tui.screens.settings.fields import PROJECT, collect_changes

            self._save_settings(collect_changes(self, PROJECT), "Project settings saved")
        except Exception as e:
            err(e, "Save failed", self)

    def _open_ca_cert(self) -> None:
        try:
            from pentool.tui.screens.proxy.screen import ProxyScreen

            proxy_screen = self.app.require_module_screen("proxy", ProxyScreen)
            proxy_screen.action_open_ca_cert()
        except Exception as e:
            err(e, "Install CA cert failed", self)

    def _save_network_settings(self) -> None:
        try:
            from pentool.tui.screens.settings.fields import NETWORK, collect_changes

            changes = collect_changes(self, NETWORK)
            # The scan-marker keys are legacy global config defaults. Runtime
            # behavior is per project now; their widgets are saved separately
            # into project_settings and must not be written back to config.yaml.
            for key in (
                "scan_marker_enabled",
                "scan_marker_name",
                "scan_marker_value",
                "host_rate_limit_enabled",
                "host_rate_limit_rps",
            ):
                changes.pop(key, None)
            self._save_settings(changes, "Network settings saved")
        except Exception as e:
            err(e, "Save failed", self)
        self._save_custom_header_from_fields()
        self._save_host_limit_from_fields()

    def _save_privacy_settings(self) -> None:
        try:
            from pentool.tui.screens.settings.fields import PRIVACY, collect_changes

            self._save_settings(collect_changes(self, PRIVACY), "Privacy settings saved")
        except Exception as e:
            err(e, "Save failed", self)

    @on(Switch.Changed, "#set-ai-enabled")
    def _on_ai_switch_changed(self, event: Switch.Changed) -> None:
        """Live-save at switch toggle — persists only ai_enabled."""
        changes = {"ai_enabled": event.switch.value}
        self._save_settings(changes, "AI toggled")

    def _save_ai_settings(self) -> None:
        """Save the AI settings."""
        try:
            from pentool.services.ai.factory import AI_MODELS_DIR

            cfg = getattr(self.app, "_cfg", None)
            if cfg is None:
                self.err(Exception("Config not loaded"), "Config not loaded")
                return

            changes: dict[str, object] = {}
            try:
                port_v = self.query_one("#set-ai-mcp-port", Input).value.strip()
                changes["ai_mcp_port"] = int(port_v) if port_v else 0
            except Exception:
                # The port stays as before even though the user changed it: silence
                # turns this into "the setting was not saved".
                logger.warning("settings: ai_mcp_port not collected", exc_info=True)
            try:
                model_v = self.query_one("#set-ai-model-path", Input).value.strip()
                if model_v:
                    changes["ai_mcp_model_path"] = model_v
                elif AI_MODELS_DIR.exists():
                    models = list(AI_MODELS_DIR.iterdir())
                    if models:
                        changes["ai_mcp_model_path"] = str(models[0])
            except Exception:
                logger.warning("settings: ai_mcp_model_path not collected", exc_info=True)

            self._save_settings(changes, "AI settings saved")
        except Exception as e:
            err(e, "Save failed", self)

    # ── License actions ────────────────────────────────────────────────────────

    def _do_activate_license(self) -> None:
        try:
            key = self.query_one("#license-key-input", Input).value.strip()
        except NoMatches:
            # An empty key below yields a clear "Enter a license key first" —
            # that is the right user-facing outcome, but the reason is different.
            logger.warning("settings: license key input unreadable", exc_info=True)
            key = ""
        if not key:
            self.notify_user("Enter a license key first", severity="warning", timeout=3)  # type: ignore[attr-defined]
            return
        self.run_worker(self._async_activate(key), exclusive=True, name="license-activate")

    async def _async_activate(self, key: str) -> None:
        """Async activation worker."""
        from pentool.core.license import activate_license, reassign_license, refresh_session_license

        self.notify_user("Activating license…", timeout=2)  # type: ignore[attr-defined]
        try:
            info = await activate_license(key)
            if not info.valid and ("slots in use" in info.error or "bound to another machine" in info.error):
                # Offer to release the old binding
                from pentool.tui.dialogs.confirm import ConfirmDialog

                confirmed = await self.app.push_screen_wait(  # type: ignore[attr-defined]
                    ConfirmDialog(
                        title="License already in use",
                        message=(
                            f"This key is already activated on another machine.\n\n"
                            f"{esc(info.error)}\n\n"
                            "Do you want to deactivate the old machine and "
                            "activate this one instead?"
                        ),
                        confirm_text="Yes, reassign to this machine",
                        cancel_text="Cancel",
                    )
                )
                if confirmed:
                    self.notify_user("Reassigning license…", timeout=2)  # type: ignore[attr-defined]
                    info = await reassign_license(key)
                else:
                    refresh_session_license(info)
                    self.call_after_refresh(self._refresh_license_ui)
                    return
            refresh_session_license(info)
            if info.valid:
                plan = esc(info.plan.upper())
                # A restart is genuinely required: PRO modules are imported when
                # the process starts (the package is added to sys.path in
                # `pentool/__main__.py`), so Scanner/Recon stay unavailable in this
                # session even though the license now allows them. Saying so beats
                # "I paid and the module is still locked".
                self.notify_user(  # type: ignore[attr-defined]
                    f"✓ License activated: {plan}\nRestart Pentool to use PRO modules (Scanner, Recon).",
                    timeout=8,
                )
            else:
                self.err(Exception(info.error), "License activation failed")
        except Exception as exc:
            err(exc, "License activation failed", self)
        self.call_after_refresh(self._refresh_license_ui)

    def _do_deactivate_license(self) -> None:
        """Deactivate the license online (notify server then remove cached data)."""
        self.run_worker(self._async_deactivate(), exclusive=True, name="license-deactivate")

    async def _async_deactivate(self) -> None:
        """Async deactivation worker."""
        from pentool.core.license import deactivate_license, refresh_session_license

        self.notify_user("Deactivating license…", timeout=2)  # type: ignore[attr-defined]
        try:
            await deactivate_license()
            refresh_session_license()
            # Same reason as on activation: the PRO modules already imported in
            # this process keep working until a restart, so say it out loud.
            self.notify_user(  # type: ignore[attr-defined]
                "✓ License deactivated\nRestart Pentool to unload PRO modules.",
                timeout=6,
            )
        except Exception as exc:
            err(exc, "Deactivation error", self)
        self.call_after_refresh(self._refresh_license_ui)

    def _do_start_trial(self) -> None:
        """Ask the licence server for the 14-day trial (no key, one per machine)."""
        self.run_worker(self._async_start_trial(), exclusive=True, name="license-trial")

    async def _async_start_trial(self) -> None:
        """Trial worker: the server issues a real PRO key with an expiry date."""
        from pentool.core.license import get_session_license, refresh_session_license, start_trial

        current = get_session_license()
        if current.valid and current.plan != "free":
            # One trial per machine is enforced server-side, but saying it before the
            # request is cheaper than an error after it — and PRO is already on.
            self.notify_user(  # type: ignore[attr-defined]
                f"PRO is already active ({esc(current.plan.upper())}). Nothing to do.",
                timeout=4,
            )
            return

        self.notify_user("Starting the 14-day trial…", timeout=3)  # type: ignore[attr-defined]
        try:
            info = await start_trial()
            refresh_session_license(info)
            if info.valid:
                self.notify_user(  # type: ignore[attr-defined]
                    "✓ Trial started: PRO for 14 days\nRestart Pentool to load PRO modules (Scanner, Recon).",
                    timeout=8,
                )
                # The tabs unlock only after a restart, but the lock state in this
                # session should not contradict the licence that is now cached.
                refresh_tab_locks = getattr(self.app, "_refresh_tab_locks", None)
                if callable(refresh_tab_locks):
                    refresh_tab_locks()
            else:
                self.err(Exception(info.error or "the trial was not issued"), "Trial failed")
        except Exception as exc:
            # `err()` reports to the user; the traceback goes to the log because a
            # network or signature failure here is invisible otherwise.
            logger.warning("license trial failed", exc_info=True)
            err(exc, "Trial failed", self)
        self.call_after_refresh(self._refresh_license_ui)
