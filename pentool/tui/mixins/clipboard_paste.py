"""ClipboardPasteMixin — one handler that fills the input a `PasteButton` names.

Handlers are declared by naming convention (`on_paste_button_paste_requested`), not with
`@on(...)`: Textual registers decorators only on the concrete class, so a plain mixin's
`@on` handlers never fire (ADR-3). Name-based handlers are resolved over the MRO.
"""

from __future__ import annotations

from pentool.core.logging import get_logger
from pentool.tui.widgets.paste_button import PasteButton

logger = get_logger(__name__)


class ClipboardPasteMixin:
    """Paste-from-clipboard for every `PasteButton` on the screen."""

    def on_paste_button_paste_requested(self, event: PasteButton.PasteRequested) -> None:
        """Append the clipboard text to the input the button points at."""
        from textual.widgets import Input

        from pentool.utils.copy_as import paste_from_clipboard

        event.stop()
        text = paste_from_clipboard()
        if not text:
            self._notify_paste("Nothing in clipboard", severity="warning")
            return
        try:
            widget = self.query_one(f"#{event.button.target_input}", Input)
        except Exception:  # noqa: BLE001 — the row may be hidden behind a tab switch
            logger.warning(
                "paste: input #%s not found for %r", event.button.target_input, event.button.id, exc_info=True
            )
            self._notify_paste("Paste target is not available", severity="warning")
            return
        widget.value = f"{widget.value or ''}{text}"
        widget.cursor_position = len(widget.value)
        self._notify_paste("Pasted")

    def _notify_paste(self, message: str, *, severity: str = "information") -> None:
        """Best-effort toast: a screen mounted without an App must not raise."""
        try:
            self.notify_user(message, severity=severity, timeout=2)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — notifications are a courtesy here
            logger.debug("paste: notification not shown: %s", message)
