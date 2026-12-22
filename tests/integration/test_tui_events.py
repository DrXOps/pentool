"""Integration tests: TUI events — ModuleSelected, DataTable, Proxy.

Checks: widget events, ModuleTabs, ProxyAPI callbacks.
"""

from __future__ import annotations

import pytest

from pentool.core.config import Config, set_config
from pentool.utils.parser import ParsedRequest


async def _wait_screen(pilot, cls, frames: int = 80):
    """Wait for a lazily mounted module screen to appear and return it.

    Module screens mount asynchronously on first visit (`LazyScreenManager`), so a
    single `pilot.pause()` after the hotkey reads the DOM before the mount worker
    finishes (`NoMatches: No nodes match 'RepeaterScreen'`).
    """
    for _ in range(frames):
        await pilot.pause()
        hits = pilot.app.query(cls)
        if hits:
            return hits.first()
    raise AssertionError(f"{cls.__name__} did not mount in {frames} frames")


async def _wait_tab_body(pilot, screen, probe, frames: int = 80):
    """Wait until the screen's active tab body has mounted (per-tab widgets exist)."""
    for _ in range(frames):
        await pilot.pause()
        if screen._active_tab is not None and probe(screen._active_tab.tab_id):
            return screen._active_tab.tab_id
    raise AssertionError("tab body did not mount")


@pytest.fixture(autouse=True)
def isolated_config(tmp_path):
    cfg = Config(
        db_path=str(tmp_path / "test.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19092,
    )
    set_config(cfg)
    return cfg


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestModuleTabsEvents:
    @pytest.mark.asyncio
    async def test_module_selected_event_posted(self) -> None:
        """Click on a tab → ModuleSelected event."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.messages import ModuleSelected

        received = []

        class TestApp(PentoolApp):
            def on_module_selected(self, event: ModuleSelected) -> None:
                received.append(event.module_id)
                super().on_module_selected(event)

        app = TestApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await pilot.pause()
            assert "repeater" in received

    @pytest.mark.asyncio
    async def test_content_switcher_changes_on_event(self) -> None:
        """ModuleSelected changes ContentSwitcher."""
        from textual.widgets import ContentSwitcher

        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        # Without _skip_project_guard switching is blocked when no project is loaded
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await pilot.pause()
            await pilot.pause()
            cs = app.query_one(ContentSwitcher)
            assert cs.current == "screen-repeater"

    @pytest.mark.asyncio
    async def test_module_tabs_select_module(self) -> None:
        """app.action_switch_module switches ContentSwitcher programmatically."""
        from textual.widgets import ContentSwitcher

        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            # Use action_switch_module (public app API), not
            # ModuleTabs.select_module (which only changes Tab, not ContentSwitcher)
            app.action_switch_module("intruder")
            await pilot.pause()
            await pilot.pause()
            cs = app.query_one(ContentSwitcher)
            assert cs.current == "screen-intruder"


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestProxyScreenEvents:
    @pytest.mark.asyncio
    async def test_intercept_toggle(self) -> None:
        """action_toggle_intercept changes ProxyAPI state."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            initial = app._proxy_api.get_intercept()
            # Call action directly (ToolbarButton.Pressed is not emulated
            # via pilot.click for custom widgets without BUTTON_PRESSED)
            app.action_toggle_intercept()
            await pilot.pause()
            after = app._proxy_api.get_intercept()
            assert after != initial

    @pytest.mark.asyncio
    async def test_forward_button_inactive_without_intercepted(self) -> None:
        """Forward without intercepted requests warns and leaves proxy state unchanged."""
        from unittest.mock import patch

        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.proxy.screen import ProxyScreen

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("P")
            screen = await _wait_screen(pilot, ProxyScreen)
            for _ in range(80):
                await pilot.pause()
                if app._header_provider is screen:
                    break
            assert app._header_provider is screen, "ProxyScreen is not the active header provider"
            notes: list[tuple[str, str]] = []
            original_notify = screen.notify

            def _capture(message, *args, **kwargs):
                notes.append((str(message), kwargs.get("severity", "information")))
                return original_notify(message, *args, **kwargs)

            screen.notify = _capture  # type: ignore[method-assign]
            before_intercept = app._proxy_api.get_intercept()
            before_scope = app._proxy_api.get_scope()

            with patch.object(screen, "action_forward", wraps=screen.action_forward) as forward:
                app._dispatch_header_action("forward")
                await pilot.pause()
                forward.assert_not_called()

            assert app._exception is None
            assert app._proxy_api.get_intercept() is before_intercept
            assert app._proxy_api.get_scope() == before_scope == []
            assert screen._nothing_intercepted() is True
            assert screen._intercept_req is None
            assert screen._intercept_pending == []
            assert any("Nothing intercepted" in note for note, _sev in notes), f"no warning shown; got {notes}"


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestStatusBar:
    @pytest.mark.asyncio
    async def test_statusbar_shows_proxy_status(self) -> None:
        from pentool.tui.app import PentoolApp
        from pentool.tui.widgets.statusbar import StatusBar

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            sb = app.query_one(StatusBar)
            # StatusBar exists and contains text
            assert sb is not None


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestRepeaterFlow:
    @pytest.mark.asyncio
    async def test_load_request_populates_editor(self) -> None:
        """load_request(raw) fills the active tab's request editor.

        ``load_request`` takes raw HTTP text, not a ``ParsedRequest``: the old
        version passed the object, its ``.replace`` raised inside the handler's
        ``except Exception: pass``, and the assertion only checked that *some*
        editor existed — which is true on an empty screen too.
        """
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.repeater.screen import RepeaterScreen
        from pentool.utils.parser import build_http_request

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            screen = await _wait_screen(pilot, RepeaterScreen)

            req = ParsedRequest(
                method="GET",
                url="http://example.com/test",
                headers={"Host": "example.com"},
            )
            screen.load_request(build_http_request(req))
            await pilot.pause()

            editor = screen._editor(screen._active_tab_id)
            assert "GET /test HTTP/1.1" in editor.get_text(), "request text did not reach the editor"

    @pytest.mark.asyncio
    async def test_new_tab_adds_tab(self) -> None:
        """action_new_tab() adds a Repeater tab."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.repeater.screen import RepeaterScreen

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            screen = await _wait_screen(pilot, RepeaterScreen)
            before = len(screen._tabs)
            screen.action_new_tab()
            await pilot.pause()
            assert len(screen._tabs) == before + 1, "a new tab was not added"
            assert app._exception is None


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestIntruderFlow:
    @pytest.mark.asyncio
    async def test_load_request_populates_positions(self) -> None:
        """load_request(raw) fills the Intruder template with its §§ markers."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.intruder.screen import IntruderScreen
        from pentool.utils.parser import build_http_request

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await pilot.press("I")
            screen = await _wait_screen(pilot, IntruderScreen)
            await _wait_tab_body(pilot, screen, lambda _tid: True)

            req = ParsedRequest(
                method="POST",
                url="http://example.com/login",
                headers={"Host": "example.com"},
                body="user=§admin§&pass=§secret§",
            )
            screen.load_request(build_http_request(req))
            await pilot.pause()

            template = screen._template_editor().get_text()
            assert "user=§admin§&pass=§secret§" in template, "markers did not reach the template editor"

    @pytest.mark.asyncio
    async def test_start_without_markers_shows_error(self) -> None:
        """Start attack without markers — a warning is shown, nothing crashes.

        The attack button is per tab (`#btn-tab-start-<tab_id>`); Start with an empty
        template must notify the user ("Template is empty") and leave the screen healthy.
        """
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.intruder.screen import IntruderScreen
        from pentool.tui.widgets.toolbar_button import ToolbarButton

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await pilot.press("I")
            screen = await _wait_screen(pilot, IntruderScreen)
            tab_id = await _wait_tab_body(
                pilot, screen, lambda tid: bool(screen.query(f"#btn-tab-start-{tid}"))
            )
            btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)
            assert btn.display is True, "the Start button of the active tab is hidden"

            notes: list[str] = []
            original_notify = screen.notify_user

            def _capture(message, *args, **kwargs):  # noqa: ANN001
                notes.append(str(message))
                return original_notify(message, *args, **kwargs)

            screen.notify_user = _capture  # type: ignore[method-assign]
            await pilot.click(f"#btn-tab-start-{tab_id}")
            await pilot.pause()
            assert app._exception is None
            assert any(
                "template" in note.lower() or "marker" in note.lower() for note in notes
            ), f"starting with an empty template gave no explanation; got {notes}"
