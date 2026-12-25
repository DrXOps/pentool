"""E2E: cross-module flow — Repeater send (mocked transport), then switch to Intruder.

Guards that both modules mount, keep their per-tab action buttons and leave the app
without an unhandled exception when a user hops between them. No network call is made.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pentool.tui.app import PentoolApp
from pentool.tui.screens.intruder.screen import IntruderScreen
from pentool.tui.screens.repeater.screen import RepeaterScreen
from pentool.tui.widgets.toolbar_button import ToolbarButton

RAW_REQUEST = "GET /api?x=1 HTTP/1.1\r\nHost: t.test\r\n\r\n"
SEND_TARGET = "pentool.tui.screens.repeater.screen.RepeaterService.send_request"


async def _wait_for(pilot, screen_cls, tries: int = 60):
    """Pause until the requested screen is mounted (or fail with a clear message)."""
    for _ in range(tries):
        await pilot.pause()
        hits = pilot.app.query(screen_cls)
        if hits:
            return hits.first()
    raise AssertionError(f"{screen_cls.__name__} did not mount in {tries} pauses")


async def _wait_editor_text(editor, pilot, needle: str, tries: int = 120) -> str:
    """Wait until the Repeater editor text shows the loaded request.

    `load_raw` updates the editor asynchronously; asserting in the same frame read the
    previous (default) request text and made the full-suite run timing-dependent.
    """
    for _ in range(tries):
        text = editor.get_text()
        if needle in text:
            return text
        await pilot.pause()
    raise AssertionError(f"Repeater editor did not show {needle!r} after {tries} pauses (text={editor.get_text()!r})")


async def _wait_active_editor(screen: RepeaterScreen, pilot, tries: int = 120):
    """Wait until the Repeater has an active tab and its request editor is mounted.

    The screen widget appears in the DOM before its first tab is created; calling
    `_editor()` in that window queried `#req-editor-None` (NoMatches) and made this
    file timing-dependent in full-suite runs.
    """
    last_error: Exception | None = None
    for _ in range(tries):
        tab_id = screen._active_tab_id
        if tab_id:
            try:
                return screen._editor(tab_id)
            except Exception as exc:  # noqa: BLE001 - the tab body mounts a frame after the tab
                last_error = exc
        await pilot.pause()
    raise AssertionError(
        f"Repeater active tab/editor not ready after {tries} pauses "
        f"(active_tab_id={screen._active_tab_id!r}, last error={last_error!r})"
    )


def _fake_ok_send() -> AsyncMock:
    """A transport that answers 200 OK instantly, with no network I/O."""
    reply = SimpleNamespace(status=200, headers={}, body="ok", reason="OK")
    return AsyncMock(return_value=(reply, 5.0, None))


def _start_button(screen: IntruderScreen) -> tuple[object, ToolbarButton]:
    tab = screen._active_tab
    assert tab is not None, "Intruder mounted without an active tab"
    return tab, screen.query_one(f"#btn-tab-start-{tab.tab_id}", ToolbarButton)


@pytest.mark.e2e
class TestRepeaterIntruderFlow:
    async def test_open_repeater_and_load_request(self) -> None:
        """Step 1: R opens Repeater; the raw request lands in the active editor."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            screen = await _wait_for(pilot, RepeaterScreen)
            assert app._exception is None
            editor = await _wait_active_editor(screen, pilot)
            editor.load_raw(RAW_REQUEST)
            await _wait_editor_text(editor, pilot, "/api?x=1")
            await pilot.pause()
            text = editor.get_text()
            assert "/api?x=1" in text, f"editor text lost the target: {text!r}"
            assert app._exception is None

    async def test_send_with_mocked_transport(self, monkeypatch) -> None:
        """Step 2: clicking the active tab's Send uses the mocked service, once at most."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            screen = await _wait_for(pilot, RepeaterScreen)
            fake_send = _fake_ok_send()
            monkeypatch.setattr(SEND_TARGET, fake_send)
            editor = await _wait_active_editor(screen, pilot)
            editor.load_raw(RAW_REQUEST)
            await _wait_editor_text(editor, pilot, "/api?x=1")
            await pilot.pause()
            tab_id = screen._active_tab_id
            assert tab_id, "Repeater mounted without an active tab"
            send = screen.query_one(f"#rep-act-send-{tab_id}", ToolbarButton)
            assert send.display is True, "the Send button of the active tab is hidden"
            await pilot.click(f"#rep-act-send-{tab_id}")
            for _ in range(10):
                await pilot.pause()
            assert app._exception is None
            assert fake_send.await_count <= 1, "Send fired more than once per click"

    async def test_switch_to_intruder_fresh_tab_has_start(self) -> None:
        """Step 3: I opens Intruder; the fresh tab offers Start and a disabled Stop."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await _wait_for(pilot, RepeaterScreen)
            assert app._exception is None
            await pilot.press("I")
            intruder = await _wait_for(pilot, IntruderScreen)
            assert app._exception is None
            tab, start = _start_button(intruder)
            assert start.display is True, "Start is hidden on a fresh Intruder tab"
            assert start.label == "▶ Start", f"fresh tab shows {start.label!r}"
            stop_hits = intruder.query(f"#btn-tab-stop-{tab.tab_id}")
            if stop_hits:
                # Stop exists in the fresh tab but must not be clickable before an attack.
                assert stop_hits.first().disabled is True, "Stop enabled before any attack"
            assert app._exception is None

    async def test_full_flow_no_exception(self, monkeypatch) -> None:
        """Steps 1-4 in one session: Repeater send, then Intruder mount."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            screen = await _wait_for(pilot, RepeaterScreen)
            monkeypatch.setattr(SEND_TARGET, _fake_ok_send())
            editor = await _wait_active_editor(screen, pilot)
            editor.load_raw(RAW_REQUEST)
            await _wait_editor_text(editor, pilot, "/api?x=1")
            await pilot.pause()
            assert "/api?x=1" in editor.get_text()
            assert app._exception is None
            await pilot.click(f"#rep-act-send-{screen._active_tab_id}")
            for _ in range(10):
                await pilot.pause()
            assert app._exception is None
            await pilot.press("I")
            intruder = await _wait_for(pilot, IntruderScreen)
            _tab, start = _start_button(intruder)
            assert start.display is True
            assert app._exception is None
