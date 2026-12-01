"""PasteButton — a flat ⎘ button that writes the clipboard into one input.

Settings (header name/value, licence key) and the Recon host field are typed by copy-pasting
from a ticket, a mail or a licence e-mail; until now the only way was Shift+Ins with the
right field focused. The button names its target input by id, so a screen only places it in
the row and inherits the behaviour from `ClipboardPasteMixin`.
"""

from __future__ import annotations

from textual.message import Message

from pentool.tui.widgets.toolbar_button import ToolbarButton


class PasteButton(ToolbarButton):
    """Flat `⎘` button for one input: `PasteButton("license-key-input")`."""

    class PasteRequested(Message):
        """The button was clicked; the handler reads the clipboard and fills the input."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, button: "PasteButton") -> None:
            super().__init__()
            self.button = button

        @property
        def control(self) -> "PasteButton":
            return self.button

    def __init__(self, input_id: str, *, tooltip: str = "Paste from clipboard") -> None:
        super().__init__("⎘", f"paste-{input_id}", tooltip=tooltip, classes="paste-button")
        #: Id of the `Input` this button fills (without the leading `#`).
        self.target_input = input_id

    def on_click(self) -> None:
        """Post PasteRequested instead of Pressed: the clipboard read belongs to the owner."""
        if not self.disabled:
            self.post_message(self.PasteRequested(self))
