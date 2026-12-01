"""PasteButton — read the clipboard and hand the text to its owner.

The owner of the target decides what "paste" means (replace the selection, append at the
cursor, fill a form field), so the button does not touch the widget: it reads the clipboard,
flashes the result in place and posts `Pasted` with the text. A screen that knows nothing
about clipboard backends (WSL interop, xclip, Wayland, tkinter) stays a screen.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from pentool.core.logging import get_logger
from pentool.utils import copy_as

from .clipboard_button import ClipboardButton

logger = get_logger(__name__)

#: Optional hook that receives the pasted text (a screen may want to insert it itself
#: instead of listening to `Pasted`).
Sink = Callable[[str], None]


class PasteButton(ClipboardButton):
    """Paste-from-clipboard button with an in-place confirmation.

    Example::

        yield PasteButton("Paste", on_text=lambda text: self._insert(text))

        @on(PasteButton.Pasted)
        def _pasted(self, event: PasteButton.Pasted) -> None:
            self.log.info("pasted %d chars, ok=%s", len(event.text), event.ok)
    """

    DEFAULT_ICON: ClassVar[str] = "➔"
    DEFAULT_DONE_ICON: ClassVar[str] = "✓"
    DEFAULT_FAIL_ICON: ClassVar[str] = "✗"
    DEFAULT_DONE_LABEL: ClassVar[str] = "Pasted"
    DEFAULT_FAIL_LABEL: ClassVar[str] = "Empty"

    class Pasted(ClipboardButton.Feedback):
        """The button ran: the text it read (empty when the clipboard had none)."""

    def __init__(
        self,
        label: str = "Paste",
        *,
        on_text: Sink | None = None,
        icon: str | None = None,
        pasted_icon: str | None = None,
        failed_icon: str | None = None,
        pasted_label: str | None = None,
        failed_label: str | None = None,
        feedback_timeout: float | None = None,
        compact: bool = False,
        tooltip: str | None = None,
        variant: str = "default",
        id: str | None = None,
        classes: str = "",
    ) -> None:
        """
        Args:
            label: text next to the icon in the idle state.
            on_text: optional sink called with the pasted text, before `Pasted` is posted.
            icon: idle glyph.
            pasted_icon / failed_icon: glyphs of the confirmation and of the failure.
            pasted_label / failed_label: words for the confirmation and the failure.
            feedback_timeout: how long the flash lasts, in seconds.
            compact: one line high and frameless.
            tooltip: hover hint.
            variant: the ordinary Textual button variant for the idle state.
        """
        super().__init__(
            label,
            icon=icon,
            done_icon=pasted_icon,
            fail_icon=failed_icon,
            done_label=pasted_label,
            fail_label=failed_label,
            feedback_timeout=feedback_timeout,
            compact=compact,
            tooltip=tooltip,
            variant=variant,  # type: ignore[arg-type]
            id=id,
            classes=classes,
        )
        self._on_text = on_text

    # ── public API ─────────────────────────────────────────────────────────────

    def set_sink(self, on_text: Sink | None) -> None:
        """Point the button at another consumer (the active tab changed)."""
        self._on_text = on_text

    def paste(self) -> str | None:
        """Read the clipboard, hand the text on and show the confirmation."""
        text = self._read_clipboard()
        if not text:
            self.show_feedback(False)
            self.post_message(self.Pasted(self, "", False))
            return None

        sink = self._on_text
        if sink is not None:
            try:
                sink(text)
            except Exception:
                # The consumer failed, so the paste did not happen — that is a failure,
                # not a success, and the traceback explains why.
                logger.warning("paste: sink failed", exc_info=True)
                self.show_feedback(False)
                self.post_message(self.Pasted(self, text, False))
                return None

        self.show_feedback(True)
        self.post_message(self.Pasted(self, text, True))
        return text

    # ── internals ──────────────────────────────────────────────────────────────

    def _trigger(self) -> None:
        self.paste()

    def _read_clipboard(self) -> str:
        """The clipboard text, or an empty string when there is none (or no backend)."""
        try:
            return copy_as.paste_from_clipboard() or ""
        except Exception:
            # A clipboard backend that raises is the same outcome for the user as an
            # empty clipboard; the reason has to stay in the log, though.
            logger.warning("paste: clipboard backend failed", exc_info=True)
            return ""
