"""PasteButton + ClipboardPasteMixin: one button that fills the input it names.

Settings (header name/value, licence key) and the Recon host field are typed by pasting from
a ticket, a mail or a licence e-mail. The button names its target input by id, the mixin's
name-based handler (ADR-3: no `@on` in plain mixins) reads the clipboard and appends.
"""

from __future__ import annotations

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Input

from pentool.tui.mixins.clipboard_paste import ClipboardPasteMixin
from pentool.tui.widgets.paste_button import PasteButton


class _App(ClipboardPasteMixin, App):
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


@pytest.fixture
def clipboard(monkeypatch: pytest.MonkeyPatch) -> dict:
    state: dict = {"text": "PASTED-KEY"}
    monkeypatch.setattr("pentool.utils.copy_as.paste_from_clipboard", lambda: state["text"])
    return state


async def test_the_button_fills_the_input_it_names(clipboard) -> None:
    app = _App()
    async with app.run_test() as pilot:
        await pilot.pause()
        button = app.query_one(PasteButton)

        assert button.target_input == "target-input"
        assert button.id == "paste-target-input"

        await pilot.click(button)
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert app.query_one("#target-input", Input).value == "PASTED-KEY"
        assert any("Pasted" in notice for notice in app.notices)


async def test_pasting_appends_to_what_is_already_typed(clipboard) -> None:
    app = _App()
    async with app.run_test() as pilot:
        await pilot.pause()
        field = app.query_one("#target-input", Input)
        field.value = "X-"

        await pilot.click(app.query_one(PasteButton))
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert field.value == "X-PASTED-KEY"
        assert field.cursor_position == len(field.value)


async def test_an_empty_clipboard_warns_and_leaves_the_field(clipboard) -> None:
    clipboard["text"] = None
    app = _App()
    async with app.run_test() as pilot:
        await pilot.pause()
        field = app.query_one("#target-input", Input)

        await pilot.click(app.query_one(PasteButton))
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert field.value == "", "пустой буфер не должен менять поле"
        assert any("clipboard" in notice.lower() for notice in app.notices)


def test_settings_rows_with_paste_buttons_are_declared() -> None:
    """The three inputs the owner named carry the button in their spec."""
    from pentool.tui.screens.settings.fields import NETWORK, PRIVACY

    specs = {spec.widget_id: spec for spec in (*NETWORK.fields, *PRIVACY.fields)}
    for widget_id in ("set-scan-marker-name", "set-scan-marker-value"):
        assert specs[widget_id].paste is True, f"{widget_id} без кнопки вставки"
