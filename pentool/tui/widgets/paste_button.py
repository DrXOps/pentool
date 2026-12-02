"""PasteButton — a flat paste button that writes the clipboard into one input.

Settings (header name/value, licence key) and the Recon host field are typed by copy-pasting
from a ticket, a mail or a licence e-mail; until now the only way was Shift+Ins with the
right field focused. The button names its target input by id, so a screen only places it in
the row and inherits the behaviour from `ClipboardPasteMixin`.
"""

from __future__ import annotations

from textual.message import Message

from pentool.core.logging import get_logger
from pentool.tui.widgets.toolbar_button import ToolbarButton

logger = get_logger(__name__)


def _paste_icon() -> str:
    """The icon the request/response panels use for "paste", from the same settings.

    It used to be a hard-coded `⎘` (U+2398), which is absent from the owner's terminal font
    and rendered as an empty rectangle next to the field. `ContentPanel` already owns the icon
    sets (unicode / ascii / emoji, chosen in Settings → Interface), so the field button looks
    exactly like the panel button.
    """
    try:
        from pentool.tui.widgets.content_panel import ContentPanel

        return ContentPanel.button_label("paste")
    except Exception:  # noqa: BLE001 — a missing icon must not break the field
        logger.debug("paste button: icon set not resolved, using the panel default", exc_info=True)
        return "➔"


class PasteButton(ToolbarButton):
    """Flat paste button for one input: `PasteButton("license-key-input")`."""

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
        super().__init__(_paste_icon(), f"paste-{input_id}", tooltip=tooltip, classes="paste-button")
        #: Id of the `Input` this button fills (without the leading `#`).
        self.target_input = input_id

    def on_click(self) -> None:
        """Post PasteRequested instead of Pressed: the clipboard read belongs to the owner."""
        if not self.disabled:
            self.post_message(self.PasteRequested(self))
