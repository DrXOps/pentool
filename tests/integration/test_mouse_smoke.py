"""Mouse smoke test (E2E): module tab click + Proxy sub-tab click.

Covers human demand "tester must test user scenarios with the MOUSE".
Robust on purpose: skips when the PRO tree or the TUI widgets are unavailable.

Important: an app launched WITHOUT --url has no project, and module tabs
(#tab-proxy, #tab-repeater, ...) are NOT clickable until a project exists
(`app._project_loaded` is False, see `_switch_to` in `pentool/tui/app.py`).
The tests therefore mark the project as loaded before clicking module tabs —
the same flag that creating/opening a project sets in `project_manager.py`.
"""

from __future__ import annotations

import pytest

from pentool.core.config import Config, set_config


@pytest.fixture(autouse=True)
def isolated_config(tmp_path):
    """Isolated configuration for each test (same pattern as test_navigation.py)."""
    cfg = Config(
        db_path=str(tmp_path / "test.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19091,
    )
    set_config(cfg)
    return cfg


async def _wait_until(pilot, predicate, timeout: float = 8.0) -> bool:
    """Pause/render in small steps until predicate() is truthy or timeout."""
    waited = 0.0
    while waited < timeout:
        await pilot.pause(0.1)
        waited += 0.1
        if predicate():
            return True
    return predicate()


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestMouseSmoke:
    @pytest.mark.asyncio
    async def test_click_module_tab_and_proxy_subtab(self) -> None:
        """M1/M2 smoke: click Repeater tab, click Proxy tab, click Intercept chip."""
        try:
            from pentool.tui.app import PentoolApp
            from pentool.tui.screens.proxy.screen import ProxyScreen
        except Exception as exc:  # pragma: no cover - environment guard
            pytest.skip(f"TUI/PRO tree unavailable: {exc}")

        app = PentoolApp()
        app._project_loaded = True  # project created via Ctrl+N/UI before tabs are clickable
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app._exception is None

            # 1. Mouse click on the "Repeater" module tab.
            await pilot.click("#tab-repeater")
            assert await _wait_until(pilot, lambda: app._active_module == "repeater"), (
                "module click: Repeater not active"
            )
            assert app._exception is None

            # 2. Mouse click back on the "Proxy" module tab.
            await pilot.click("#tab-proxy")
            assert await _wait_until(pilot, lambda: app._active_module == "proxy"), "module click: Proxy not active"
            assert await _wait_until(pilot, lambda: len(app.query(ProxyScreen)) > 0), "ProxyScreen not mounted"
            assert app._exception is None

            # 3. Mouse click the "Intercept" sub-tab chip in the module header.
            #    Header chips are ToolbarButtons #hdr-tab-1..5 with data_tab set:
            #    1 Intercept, 2 HTTP History, 3 WS History.
            assert await _wait_until(pilot, lambda: app.query_one("#hdr-tab-1").region.width > 0), (
                "header chips not drawn"
            )
            await pilot.click("#hdr-tab-1")
            assert await _wait_until(pilot, lambda: app.query_one("#proxy-subtabs").active == "tab-intercept"), (
                "click: Intercept subtab not active"
            )
            assert app._exception is None

    @pytest.mark.asyncio
    async def test_click_ws_then_back_to_http_history(self) -> None:
        """M1 smoke: mouse click WS History chip, then HTTP History chip back."""
        try:
            from pentool.tui.app import PentoolApp
        except Exception as exc:  # pragma: no cover - environment guard
            pytest.skip(f"TUI/PRO tree unavailable: {exc}")

        app = PentoolApp()
        app._project_loaded = True  # project created via Ctrl+N/UI before tabs are clickable
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            from textual.widgets import TabbedContent

            # The app opens on Dashboard: mouse click opens the Proxy module first.
            await pilot.click("#tab-proxy")
            assert await _wait_until(pilot, lambda: len(app.query("#proxy-subtabs")) > 0), "Proxy module did not open"
            tabs = app.query_one("#proxy-subtabs", TabbedContent)
            assert await _wait_until(pilot, lambda: app.query_one("#hdr-tab-3").region.width > 0), (
                "header chips not drawn"
            )

            await pilot.click("#hdr-tab-3")  # WS History
            assert await _wait_until(pilot, lambda: tabs.active == "tab-ws-history"), "WS History not active via click"
            assert app._exception is None

            await pilot.click("#hdr-tab-2")  # HTTP History
            assert await _wait_until(pilot, lambda: tabs.active == "tab-http-history"), (
                "HTTP History not active via click"
            )
            assert await _wait_until(pilot, lambda: len(app.query("#request-list")) > 0), "history table not mounted"
            assert app._exception is None

    @pytest.mark.asyncio
    async def test_without_project_tab_click_is_guarded_with_notification(self) -> None:
        """No project (launch without --url): module tab click must explain, not switch."""
        try:
            from pentool.tui.app import PentoolApp
        except Exception as exc:  # pragma: no cover - environment guard
            pytest.skip(f"TUI/PRO tree unavailable: {exc}")

        app = PentoolApp()
        assert app._project_loaded is False
        messages: list[str] = []
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            original_notify = app.notify

            def _capture(message, *args, **kwargs):  # noqa: ANN001
                messages.append(str(message))
                return original_notify(message, *args, **kwargs)

            app.notify = _capture  # type: ignore[method-assign]
            await pilot.click("#tab-proxy")
            await pilot.pause(0.3)
            assert app._active_module != "proxy", "module tab opened without a project"
            assert any("project" in m.lower() for m in messages), f"no UX explanation shown; got {messages}"
            assert app._exception is None
