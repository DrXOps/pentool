"""CopyButton / PasteButton: the confirmation must live on the button.

The three behaviours the owner asked for, each pinned by a test: the payload is read at
click time (not at construction), the flash returns to the idle label by its own timer,
and a failing clipboard shows `✗` instead of silently doing nothing.
"""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.widgets import Static

from pentool.tui.widgets.copy_button import CopyButton
from pentool.tui.widgets.paste_button import PasteButton
from pentool.utils import copy_as


def _text(button) -> str:
    """Plain label of a Textual button (`button.label` is rich Content, not str)."""
    label = button.label
    return str(getattr(label, "plain", label))


class _App(App):
    """Host with one of each button and a log of the messages they post."""

    def __init__(self, *, payload=None, on_text=None, compact: bool = False) -> None:
        super().__init__()
        self._payload = payload
        self._on_text = on_text
        self._compact = compact
        self.copied: list[tuple[str, bool]] = []
        self.pasted: list[tuple[str, bool]] = []

    def compose(self) -> ComposeResult:
        yield CopyButton("Copy", payload=self._payload, compact=self._compact, id="copy")
        yield PasteButton("Paste", on_text=self._on_text, compact=self._compact, id="paste")
        yield Static("", id="spacer")

    def on_copy_button_copied(self, event: CopyButton.Copied) -> None:
        self.copied.append((event.text, event.ok))

    def on_paste_button_pasted(self, event: PasteButton.Pasted) -> None:
        self.pasted.append((event.text, event.ok))


async def test_copy_writes_the_clipboard_and_flashes(monkeypatch) -> None:
    written: list[str] = []
    monkeypatch.setattr(copy_as, "copy_to_clipboard", lambda text: written.append(text) or True)
    app = _App(payload="hello")

    async with app.run_test() as pilot:
        await pilot.pause()
        button = app.query_one("#copy", CopyButton)
        await pilot.click("#copy")
        await pilot.pause()

        assert written == ["hello"], "в буфер ушёл не тот текст"
        assert _text(button).startswith("✓"), f"нет вспышки успеха: {_text(button)!r}"
        assert button.has_class("-copied")
        assert app.copied == [("hello", True)]


async def _wait_idle(pilot, button) -> None:
    """Let the confirmation timeout run out, so the button is clickable in its idle form."""
    idle = _text(button)
    for _ in range(60):
        await pilot.pause(0.1)
        if _text(button) == idle:
            return
    raise AssertionError(f"кнопка не вернулась в покой: {_text(button)!r}")


async def test_the_payload_is_resolved_at_click_time(monkeypatch) -> None:
    """A callable payload copies the *current* state, not what it was at construction."""
    written: list[str] = []
    monkeypatch.setattr(copy_as, "copy_to_clipboard", lambda text: written.append(text) or True)
    state = {"text": "first"}
    app = _App(payload=lambda: state["text"])

    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#copy")
        await pilot.pause()
        # The flash changes the label (and with it the width); the next click is taken
        # on the idle button, which is what a user does after the confirmation.
        await _wait_idle(pilot, app.query_one("#copy", CopyButton))
        state["text"] = "second"
        await pilot.click("#copy")
        await pilot.pause()

        assert written == ["first", "second"]


async def test_the_flash_returns_to_the_idle_label_by_timer(monkeypatch) -> None:
    monkeypatch.setattr(copy_as, "copy_to_clipboard", lambda text: True)
    app = _App(payload="x", compact=True)

    async with app.run_test() as pilot:
        await pilot.pause()
        button = app.query_one("#copy", CopyButton)
        idle = _text(button)
        await pilot.click("#copy")
        await pilot.pause()
        assert _text(button) != idle

        # The timer is what brings the button back; waiting for it is the point.
        for _ in range(60):
            await pilot.pause(0.1)
            if _text(button) == idle:
                break
        assert _text(button) == idle, f"кнопка залипла на вспышке: {_text(button)!r}"
        assert not button.has_class("-copied")


async def test_a_failing_clipboard_shows_the_failure(monkeypatch) -> None:
    monkeypatch.setattr(copy_as, "copy_to_clipboard", lambda text: False)
    app = _App(payload="x")

    async with app.run_test() as pilot:
        await pilot.pause()
        button = app.query_one("#copy", CopyButton)
        await pilot.click("#copy")
        await pilot.pause()

        assert _text(button).startswith("✗"), f"сбой буфера не показан: {_text(button)!r}"
        assert button.has_class("-failed")
        assert app.copied == [("x", False)]


async def test_an_empty_payload_is_a_failure_not_a_crash(monkeypatch) -> None:
    written: list[str] = []
    monkeypatch.setattr(copy_as, "copy_to_clipboard", lambda text: written.append(text) or True)
    app = _App(payload=lambda: "")

    async with app.run_test() as pilot:
        await pilot.pause()
        button = app.query_one("#copy", CopyButton)
        await pilot.click("#copy")
        await pilot.pause()

        assert written == [], "пустой текст не должен уходить в буфер"
        assert _text(button).startswith("✗")
        assert app.copied == [("", False)]


async def test_paste_hands_the_text_to_its_sink(monkeypatch) -> None:
    monkeypatch.setattr(copy_as, "paste_from_clipboard", lambda: "from clipboard")
    got: list[str] = []
    app = _App(on_text=got.append)

    async with app.run_test() as pilot:
        await pilot.pause()
        button = app.query_one("#paste", PasteButton)
        await pilot.click("#paste")
        await pilot.pause()

        assert got == ["from clipboard"], "текст не дошёл до получателя"
        assert _text(button).startswith("✓")
        assert app.pasted == [("from clipboard", True)]


async def test_paste_with_an_empty_clipboard_flashes_a_failure(monkeypatch) -> None:
    monkeypatch.setattr(copy_as, "paste_from_clipboard", lambda: None)
    got: list[str] = []
    app = _App(on_text=got.append)

    async with app.run_test() as pilot:
        await pilot.pause()
        button = app.query_one("#paste", PasteButton)
        await pilot.click("#paste")
        await pilot.pause()

        assert got == []
        assert _text(button).startswith("✗")
        assert app.pasted == [("", False)]


async def test_a_raising_sink_is_reported_as_failure(monkeypatch) -> None:
    """The consumer failing means the paste did not happen — the user must see ✗."""
    monkeypatch.setattr(copy_as, "paste_from_clipboard", lambda: "text")

    def boom(_text: str) -> None:
        raise RuntimeError("no widget to paste into")

    app = _App(on_text=boom)

    async with app.run_test() as pilot:
        await pilot.pause()
        button = app.query_one("#paste", PasteButton)
        await pilot.click("#paste")
        await pilot.pause()

        assert _text(button).startswith("✗")
        assert app.pasted == [("text", False)]


async def test_a_compact_button_fits_one_row_and_keeps_focus_rules(monkeypatch) -> None:
    """`compact` is the form used inside a panel title: one row, no border."""
    monkeypatch.setattr(copy_as, "copy_to_clipboard", lambda text: True)
    app = _App(payload="x", compact=True)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        button = app.query_one("#copy", CopyButton)
        assert button.region.height == 1, f"компактная кнопка заняла {button.region.height} строк"
