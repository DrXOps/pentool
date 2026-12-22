"""Integration tests: module navigation (TUI).

Checks tab switching, ContentSwitcher, ModuleTabs via Textual Pilot.
"""

from __future__ import annotations

import pytest

from pentool.core.config import Config, set_config


async def _open(pilot, key: str, probe) -> None:
    """Press a module hotkey and wait for the lazily mounted screen to appear.

    Module screens mount asynchronously on first visit (`LazyScreenManager`), so a
    single `pilot.pause()` after the keypress is not enough — the old assertions read
    the DOM before the mount worker finished and failed with "0 nodes match". `probe`
    is a zero-argument callable that returns the widget/DOMQuery of interest.
    """
    await pilot.pause()
    await pilot.press(key)
    for _ in range(80):
        await pilot.pause()
        if probe():
            return
    await pilot.pause()


@pytest.fixture(autouse=True)
def isolated_config(tmp_path):
    """Isolated configuration for each test."""
    cfg = Config(
        db_path=str(tmp_path / "test.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19090,
    )
    set_config(cfg)
    return cfg


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestAppCompose:
    @pytest.mark.asyncio
    @pytest.mark.usefixtures("patch_tui_io")
    async def test_app_mounts_without_error(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.widgets.module_tabs import ModuleTabs
        from pentool.tui.widgets.statusbar import StatusBar

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            # App mounted without exceptions and with its core navigation widgets.
            assert app._exception is None
            assert len(app.query(ModuleTabs)) == 1
            assert len(app.query(StatusBar)) == 1
            assert app.screen is not None

    @pytest.mark.asyncio
    async def test_module_tabs_in_dom(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.widgets.module_tabs import ModuleTabs

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            tabs = app.query_one(ModuleTabs)
            assert tabs is not None

    @pytest.mark.asyncio
    async def test_statusbar_in_dom(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.widgets.statusbar import StatusBar

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            sb = app.query_one(StatusBar)
            assert sb is not None

    @pytest.mark.asyncio
    async def test_menubar_not_in_dom(self) -> None:
        """MenuBar removed from DOM (R-12) — ModuleTabs is used instead."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.widgets.module_tabs import ModuleTabs

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            # ModuleTabs is the navigation widget, no legacy MenuBar
            tabs = app.query(ModuleTabs)
            assert len(tabs) == 1

    @pytest.mark.asyncio
    async def test_proxy_screen_default_active(self) -> None:
        """The Proxy module opens on the Proxy screen (the `P` hotkey)."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.proxy.screen import ProxyScreen

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await _open(pilot, "P", lambda: app.query(ProxyScreen))
            screens = app.query(ProxyScreen)
            assert len(screens) > 0, "ProxyScreen did not mount after opening the Proxy module"


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestModuleNavigation:
    @pytest.mark.asyncio
    async def test_switch_to_repeater(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.repeater.screen import RepeaterScreen

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await _open(pilot, "R", lambda: app.query(RepeaterScreen))
            screens = app.query(RepeaterScreen)
            assert len(screens) > 0, "RepeaterScreen did not mount after the R hotkey"

    @pytest.mark.asyncio
    async def test_switch_to_intruder(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.intruder.screen import IntruderScreen

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await _open(pilot, "I", lambda: app.query(IntruderScreen))
            screens = app.query(IntruderScreen)
            assert len(screens) > 0, "IntruderScreen did not mount after the I hotkey"

    @pytest.mark.asyncio
    async def test_switch_back_to_proxy(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.proxy.screen import ProxyScreen
        from pentool.tui.screens.repeater.screen import RepeaterScreen

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await _open(pilot, "R", lambda: app.query(RepeaterScreen))
            await _open(pilot, "P", lambda: app.query(ProxyScreen))
            screens = app.query(ProxyScreen)
            assert len(screens) > 0, "ProxyScreen did not mount after R → P"

    @pytest.mark.asyncio
    async def test_switch_to_decoder(self) -> None:
        """D opens the Utils module on the Decoder tool (Decoder merged into Utils)."""
        from textual.widgets import TabbedContent

        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.utils.screen import UtilsScreen

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await _open(pilot, "D", lambda: app.query(UtilsScreen))
            screens = app.query(UtilsScreen)
            assert len(screens) > 0, "UtilsScreen did not mount after the D hotkey"
            tabs = screens.first().query_one("#utils-tabs", TabbedContent)
            assert tabs.active == "utils-decoder", "D opened Utils on the wrong sub-tab"


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestProxyScreenWidgets:
    @pytest.mark.asyncio
    async def test_http_table_in_dom(self) -> None:
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await _open(pilot, "P", lambda: app.query("#request-list"))
            table = app.query("#request-list")
            assert len(table) > 0, "#request-list is missing after opening the Proxy module"

    @pytest.mark.asyncio
    async def test_intercept_button_in_dom(self) -> None:
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await _open(pilot, "P", lambda: app.query("#hdr-state-1, #hdr-state-2"))
            btn = app.query("#hdr-state-1, #hdr-state-2")
            assert len(btn) > 0

    @pytest.mark.asyncio
    async def test_forward_button_in_dom(self) -> None:
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("P")
            for _ in range(80):
                await pilot.pause()
                if app.query(".hdr-act"):
                    break
            btn = app.query(".hdr-act")
            assert len(btn) > 0


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestRepeaterScreenWidgets:
    @pytest.mark.asyncio
    async def test_send_button_always_in_dom(self) -> None:
        """Send is a per-tab button of the active Repeater tab's action row.

        Send/Cancel/Follow/→ modules act on one request, so they live in that tab's
        row (`RepeaterScreen._build_tab_actions`) — the module strip keeps only
        ➕/➖. Button id: `rep-act-send-<tab_id>`.
        """
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.repeater.screen import RepeaterScreen
        from pentool.tui.widgets.toolbar_button import ToolbarButton

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 40)) as pilot:
            await _open(pilot, "R", lambda: app.query(RepeaterScreen))
            screen = app.query_one(RepeaterScreen)
            tab_id = screen._active_tab_id
            assert tab_id, "Repeater mounted without an active tab"
            send = screen.query_one(f"#rep-act-send-{tab_id}", ToolbarButton)
            assert send.display is True, "the active tab's Send button is hidden"
            assert send.data_action == "send"

    @pytest.mark.asyncio
    async def test_request_editor_in_dom(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.repeater.screen import RepeaterScreen
        from pentool.tui.widgets.request_editor import RequestEditor

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 40)) as pilot:
            await _open(pilot, "R", lambda: app.query(RequestEditor))
            # RepeaterScreen uses dynamic IDs like #req-editor-{tab_id}
            editors = app.query(RequestEditor)
            assert len(editors) > 0, "no request editor mounted for the Repeater tab"
            assert app.query(RepeaterScreen), "RepeaterScreen itself is missing"


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestIntruderScreenWidgets:
    @pytest.mark.asyncio
    async def test_start_button_in_dom(self) -> None:
        """Start lives in the active tab's action box: `#btn-tab-start-<tab_id>`."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.intruder.screen import IntruderScreen
        from pentool.tui.widgets.toolbar_button import ToolbarButton

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await _open(pilot, "I", lambda: app.query("#btn-tab-start-intruder-tab-1"))
            screen = app.query_one(IntruderScreen)
            tab = screen._active_tab
            assert tab is not None, "Intruder mounted without an active tab"
            btn = screen.query_one(f"#btn-tab-start-{tab.tab_id}", ToolbarButton)
            assert btn.label == "▶ Start"

    @pytest.mark.asyncio
    async def test_results_table_in_dom(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.intruder.screen import IntruderScreen
        from pentool.tui.widgets.toolbar_button import ToolbarButton  # noqa: F401

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await _open(pilot, "I", lambda: app.query("#results-table-intruder-tab-1"))
            screen = app.query_one(IntruderScreen)
            tab = screen._active_tab
            assert tab is not None
            table = screen.query(f"#results-table-{tab.tab_id}")
            assert len(table) > 0, "results table of the active Intruder tab is missing"
