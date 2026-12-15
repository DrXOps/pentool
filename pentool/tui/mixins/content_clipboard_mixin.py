"""ContentClipboardMixin — universal Copy/Paste for ContentPanel.

Handlers are declared by naming convention (``on_content_panel_copy_requested``)
rather than with ``@on(...)``. Textual collects ``@on`` handlers in
``__init_subclass__`` of the *concrete* class only (it walks ``class_dict``,
not the MRO — see ``textual/message_pump.py``), so an ``@on`` inside a plain
mixin is never registered and the handler silently never fires. Handlers
matched by name *are* resolved over the MRO, which is exactly what a mixin
needs. See docs/DECISIONS.md, ADR-3.

The clipboard is read **off the UI thread**: a backend may spawn a process (the
Windows PowerShell under WSL takes ~4.2 s to start), so a paste used to freeze
the interface while it waited. The read runs in a worker and the text lands in
the panel when it arrives.

Screens may override ``_paste_text_to_panel`` for custom insertion.
"""

from __future__ import annotations

import asyncio

from pentool.core.logging import get_logger
from pentool.tui.mixins.clipboard_paste import PASTE_WORKER_GROUP
from pentool.tui.widgets.content_panel import ContentPanel

logger = get_logger(__name__)


class ContentClipboardMixin:
    """Copy/Paste handlers for every ``ContentPanel`` on the screen.

    Copy — copies the current selection, or the whole content when nothing is
    selected. Paste — replaces the selection, or inserts at the cursor; a
    RichLog panel appends the clipboard text to its log.
    """

    def on_content_panel_copy_requested(self, event: ContentPanel.CopyRequested) -> None:
        """Copy ContentPanel text to the clipboard."""
        text = event.selection or event.text
        if not text:
            return
        from pentool.utils.copy_as import copy_to_clipboard

        if not copy_to_clipboard(text):
            # Success needs no toast: the panel button flashes the tick (owner decision
            # 2026-12-02: with the animation there is nothing left to explain). A failure
            # still has to say why.
            self._notify_clipboard("Copy failed — no clipboard backend", severity="warning")

    def on_content_panel_paste_requested(self, event: ContentPanel.PasteRequested) -> None:
        """Read the clipboard in a worker and paste into the panel that asked."""
        self.run_worker(  # type: ignore[attr-defined]
            self._paste_into_panel(event.panel),
            group=PASTE_WORKER_GROUP,
            name="clipboard-paste",
            exclusive=False,
            exit_on_error=False,
        )

    async def _paste_into_panel(self, panel: ContentPanel) -> None:
        """Read the clipboard without blocking the UI, then paste into *panel*."""
        from pentool.utils.copy_as import paste_from_clipboard

        text = await asyncio.to_thread(paste_from_clipboard)
        if not text:
            self._notify_clipboard("Nothing in clipboard", severity="warning")
            return
        if getattr(panel, "_closed", False) or not getattr(panel, "is_mounted", True):
            # The screen was switched (lazy screens unmount) while the clipboard was
            # being read: there is no panel left to paste into.
            logger.debug("paste: panel is gone before the clipboard was read")
            return
        self._paste_text_to_panel(panel, text)

    # ── Overridable ───────────────────────────────────────────────────────

    def _paste_text_to_panel(self, panel: ContentPanel, text: str) -> None:
        """Insert *text* into *panel*, replacing any active selection."""
        from rich.markup import escape
        from textual.widgets import RichLog, TextArea

        widget = panel.content_widget
        if isinstance(widget, TextArea):
            selection = widget.selection
            if selection is not None and selection.start != selection.end:
                widget.replace(text, selection.start, selection.end)
            else:
                widget.insert(text)
        elif isinstance(widget, RichLog):
            widget.write(escape(text))
        else:  # pragma: no cover — ContentPanel only composes the two above
            return
        # No "Pasted" toast: the panel button shows the tick for exactly this.

    def _notify_clipboard(self, message: str, *, severity: str = "information") -> None:
        """Show a toast; a screen mounted without an App must not raise."""
        try:
            self.notify_user(message, severity=severity, timeout=2)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — notify is best-effort by design
            return
