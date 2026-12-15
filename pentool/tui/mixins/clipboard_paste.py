"""ClipboardPasteMixin — one handler that fills the input a `PasteButton` names.

Handlers are declared by naming convention (`on_paste_button_paste_requested`), not with
`@on(...)`: Textual registers decorators only on the concrete class, so a plain mixin's
`@on` handlers never fire (ADR-3). Name-based handlers are resolved over the MRO.

The clipboard is read **off the UI thread**: a backend may spawn a process, and the
Windows PowerShell under WSL takes seconds to start (measured: ~4.2 s), so a paste
used to freeze the whole interface for that long. The read runs in a worker and the
text lands in the input when it arrives.
"""

from __future__ import annotations

import asyncio

from pentool.core.logging import get_logger
from pentool.tui.widgets.paste_button import PasteButton

logger = get_logger(__name__)

#: Worker group of a clipboard read. One group for every paste button on screen,
#: so the pending reads show up in the worker log and are cancelled with the screen.
PASTE_WORKER_GROUP = "clipboard-paste"


class ClipboardPasteMixin:
    """Paste-from-clipboard for every `PasteButton` on the screen."""

    def on_paste_button_paste_requested(self, event: PasteButton.PasteRequested) -> None:
        """Read the clipboard in a worker and fill the input the button points at."""
        event.stop()
        self.run_worker(  # type: ignore[attr-defined]
            self._paste_into_input(event.button.target_input),
            group=PASTE_WORKER_GROUP,
            name="clipboard-paste",
            exclusive=False,
            exit_on_error=False,
        )

    async def _paste_into_input(self, target_input: str) -> None:
        """Read the clipboard without blocking the UI, then append it to the input."""
        from textual.widgets import Input

        from pentool.utils.copy_as import paste_from_clipboard

        # The clipboard read spawns processes: `asyncio.to_thread` keeps the event
        # loop (and the frame) alive while it waits (measured 4.2 s for the Windows
        # PowerShell in WSL, which is what the sync call used to block on).
        text = await asyncio.to_thread(paste_from_clipboard)
        if not text:
            self._notify_paste("Nothing in clipboard", severity="warning")
            return
        try:
            widget = self.query_one(f"#{target_input}", Input)
        except Exception:  # noqa: BLE001 — the row may be hidden behind a tab switch
            logger.warning(
                "paste: input #%s not found after the clipboard read",
                target_input,
                exc_info=True,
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
