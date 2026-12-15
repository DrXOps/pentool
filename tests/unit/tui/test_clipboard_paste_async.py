"""The paste handlers must not block the UI thread while the clipboard is read.

A clipboard read can spawn a process, and the Windows PowerShell under WSL takes
seconds to start (measured ~4.2 s). The handlers used to call
`paste_from_clipboard()` synchronously, which froze the whole interface for that
long on every paste. The read now runs in a worker (`asyncio.to_thread`); these
tests pin the worker path, the responsiveness and the wait helpers the UI needs.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Input

from pentool.tui.mixins.clipboard_paste import ClipboardPasteMixin
from pentool.tui.mixins.content_clipboard_mixin import ContentClipboardMixin
from pentool.tui.widgets.content_panel import ContentPanel
from pentool.tui.widgets.paste_button import PasteButton


class _PasteApp(ClipboardPasteMixin, App):
    def __init__(self) -> None:
        super().__init__()
        self.notices: list[str] = []

    def compose(self) -> ComposeResult:
        yield Input(value="", id="target-input")
        yield PasteButton("target-input")

    def notify_user(self, message: str, *, severity: str = "information", timeout: float | None = 3) -> None:
        self.notices.append(str(message))

    def notify(self, message, **kwargs) -> None:  # type: ignore[override]
        self.notices.append(str(message))


class _PanelApp(ContentClipboardMixin, App):
    def __init__(self) -> None:
        super().__init__()
        self.pasted: list[str] = []
        self.notices: list[str] = []

    def compose(self) -> ComposeResult:
        yield ContentPanel("t", widget_type="richlog", id="cp")

    def _paste_text_to_panel(self, panel: ContentPanel, text: str) -> None:
        self.pasted.append(text)

    def notify_user(self, message: str, *, severity: str = "information", timeout: float | None = 3) -> None:
        self.notices.append(str(message))

    def notify(self, message, **kwargs) -> None:  # type: ignore[override]
        self.notices.append(str(message))


def _slow_clipboard(monkeypatch: pytest.MonkeyPatch, delay: float, text: str = "SLOW-CLIP") -> None:
    """A clipboard read that takes *delay* seconds — like the WSL PowerShell path."""

    def slow_read() -> str:
        time.sleep(delay)
        return text

    monkeypatch.setattr("pentool.utils.copy_as.paste_from_clipboard", slow_read)


@pytest.mark.asyncio
async def test_a_slow_clipboard_read_does_not_freeze_the_ui(monkeypatch) -> None:
    _slow_clipboard(monkeypatch, 0.4)
    app = _PasteApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        field = app.query_one("#target-input", Input)

        ticks = 0

        async def heartbeat() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.01)

        beat = asyncio.create_task(heartbeat())
        try:
            await pilot.click(app.query_one(PasteButton))
            # Well inside the 0.4 s read: a synchronous handler would have frozen
            # the loop here, so the text would already be in the field.
            await asyncio.sleep(0.12)
            assert field.value == "", "the UI was blocked: the paste completed synchronously"
            pending_ticks = ticks
            await app.workers.wait_for_complete()
            await pilot.pause()
        finally:
            beat.cancel()

        assert field.value == "SLOW-CLIP", "the clipboard text never reached the input"
        assert pending_ticks >= 5, f"the event loop was blocked during the read (ticks={pending_ticks})"
        assert ticks > pending_ticks, "the heartbeat stopped ticking while the read was pending"
        assert any("Pasted" in notice for notice in app.notices)


@pytest.mark.asyncio
async def test_a_panel_paste_is_read_off_the_ui_thread(monkeypatch) -> None:
    _slow_clipboard(monkeypatch, 0.3)
    app = _PanelApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.query_one(ContentPanel)

        ticks = 0

        async def heartbeat() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.01)

        beat = asyncio.create_task(heartbeat())
        try:
            panel.post_message(ContentPanel.PasteRequested(panel))
            await asyncio.sleep(0.1)
            assert app.pasted == [], "the panel was pasted synchronously"
            pending_ticks = ticks
            await app.workers.wait_for_complete()
            await pilot.pause()
        finally:
            beat.cancel()

        assert app.pasted == ["SLOW-CLIP"]
        assert pending_ticks >= 4, f"the event loop was blocked during the read (ticks={pending_ticks})"
        assert ticks > pending_ticks, "the heartbeat stopped ticking while the read was pending"


@pytest.mark.asyncio
async def test_the_worker_is_named_and_grouped(monkeypatch) -> None:
    """ADR-11: a paste worker must be cancellable with its screen."""
    _slow_clipboard(monkeypatch, 0.05)
    app = _PasteApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click(app.query_one(PasteButton))
        groups = {worker.group for worker in app.workers._workers if worker.group}
        assert "clipboard-paste" in groups, groups
        await app.workers.wait_for_complete()
        await pilot.pause()


@pytest.mark.asyncio
async def test_a_paste_after_the_panel_is_gone_is_a_no_op(monkeypatch) -> None:
    """Switching the module mid-read must not raise into the log."""
    _slow_clipboard(monkeypatch, 0.05)
    app = _PanelApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.query_one(ContentPanel)
        panel.post_message(ContentPanel.PasteRequested(panel))
        await panel.remove()
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert app.pasted == [], "a removed panel must not receive the paste"
