"""E2E: PentoolApp lifecycle — mount, compose, basic widgets."""

from __future__ import annotations

import pytest
from textual.widgets import ContentSwitcher

from pentool.tui.app import PentoolApp
from pentool.tui.screens.proxy.screen import ProxyScreen
from pentool.tui.widgets.module_tabs import ModuleTabs
from pentool.tui.widgets.statusbar import StatusBar


@pytest.mark.e2e
class TestAppLifecycle:
    async def test_app_mounts(self) -> None:
        """PentoolApp starts without exceptions, pilot.app is not None."""
        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            assert pilot.app is not None

    async def test_proxy_screen_in_dom(self) -> None:
        """ProxyScreen is reachable in the DOM: open the Proxy module the user's way.

        The Proxy module opens through the `P` hotkey (`hotkeys/defaults.py` →
        `switch_module('proxy')`); once the screen is mounted it must be in the DOM.
        The assertion reads the real screen and checks the app stayed healthy.
        """
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("P")
            for _ in range(60):
                await pilot.pause()
                if len(app.query(ProxyScreen)) > 0:
                    break
            screens = app.query(ProxyScreen)
            assert len(screens) > 0, "ProxyScreen did not mount after opening the Proxy module"
            assert app._exception is None

    async def test_module_tabs_in_dom(self) -> None:
        """ModuleTabs is present in the DOM."""
        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            tabs = app.query_one(ModuleTabs)
            assert tabs is not None

    async def test_statusbar_in_dom(self) -> None:
        """StatusBar is present in the DOM."""
        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            sb = app.query_one(StatusBar)
            assert sb is not None

    async def test_content_switcher_in_dom(self) -> None:
        """ContentSwitcher is present in the DOM."""
        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            cs = app.query_one(ContentSwitcher)
            assert cs is not None
