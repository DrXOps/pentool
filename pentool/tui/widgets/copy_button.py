"""CopyButton — copy to the clipboard and confirm it where the user clicked.

What the app did before: the panel button posted `CopyRequested`, a screen mixin wrote the
clipboard and showed a toast in the corner. Two consequences the owner reported: the
confirmation appeared far from the click, and the button looked inert (nothing changed on
it, so a second click felt ignored).

This button is self-contained: it takes the text (a ready string, or a callable resolved
*at click time* so it copies the current state), writes the clipboard itself and flashes
`✓ Copied` / `✗ Failed` for `feedback_timeout` seconds.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from pentool.core.logging import get_logger
from pentool.utils import copy_as

from .clipboard_button import ClipboardButton

logger = get_logger(__name__)

#: Where the text comes from: a ready string, or a zero-argument callable that builds it
#: at the moment of the click (the button then copies what is on screen *now*).
Payload = str | Callable[[], str] | None


class CopyButton(ClipboardButton):
    """Copy-to-clipboard button with an in-place confirmation.

    Example::

        yield CopyButton("Summary", payload=lambda: self._summary_text())

        @on(CopyButton.Copied)
        def _copied(self, event: CopyButton.Copied) -> None:
            self.log.info("copied %d chars, ok=%s", len(event.text), event.ok)
    """

    DEFAULT_ICON: ClassVar[str] = "❐"
    DEFAULT_DONE_ICON: ClassVar[str] = "✓"
    DEFAULT_FAIL_ICON: ClassVar[str] = "✗"
    DEFAULT_DONE_LABEL: ClassVar[str] = "Copied"
    DEFAULT_FAIL_LABEL: ClassVar[str] = "Failed"

    class Copied(ClipboardButton.Feedback):
        """The button ran: the text it tried to copy and whether it worked."""

    def __init__(
        self,
        label: str = "Copy",
        *,
        payload: Payload = None,
        icon: str | None = None,
        copied_icon: str | None = None,
        failed_icon: str | None = None,
        copied_label: str | None = None,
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
            payload: what to copy — a string or a zero-argument callable.
            icon: idle glyph; an ASCII variant (`[copy]`) works on any terminal.
            copied_icon / failed_icon: glyphs of the confirmation and of the failure.
            copied_label / failed_label: words for the confirmation and the failure.
            feedback_timeout: how long the flash lasts, in seconds.
            compact: one line high and frameless — fits inside a title row.
            tooltip: hover hint.
            variant: the ordinary Textual button variant for the idle state.
        """
        super().__init__(
            label,
            icon=icon,
            done_icon=copied_icon,
            fail_icon=failed_icon,
            done_label=copied_label,
            fail_label=failed_label,
            feedback_timeout=feedback_timeout,
            compact=compact,
            tooltip=tooltip,
            variant=variant,  # type: ignore[arg-type]
            id=id,
            classes=classes,
        )
        self._payload = payload

    # ── public API ─────────────────────────────────────────────────────────────

    def set_payload(self, payload: Payload) -> None:
        """Replace the source (the selected row changed, the text was cleared, …)."""
        self._payload = payload

    def copy(self, text: str | None = None) -> bool:
        """Copy *text* (or the configured payload) and show the confirmation."""
        payload = text if text is not None else self._resolve_payload()
        if not payload:
            self.show_feedback(False)
            self.post_message(self.Copied(self, "", False))
            return False

        ok = self._write_clipboard(payload)
        self.show_feedback(ok)
        self.post_message(self.Copied(self, payload, ok))
        return ok

    # ── internals ──────────────────────────────────────────────────────────────

    def _trigger(self) -> None:
        self.copy()

    def _resolve_payload(self) -> str:
        payload = self._payload
        if callable(payload):
            try:
                return str(payload() or "")
            except Exception:
                # A broken payload must not kill the button: the user sees "✗ Failed"
                # instead of a crashed app, and the traceback goes to the log.
                logger.warning("copy: payload failed", exc_info=True)
                return ""
        return str(payload or "")

    def _write_clipboard(self, text: str) -> bool:
        """System clipboard plus OSC 52 — the second path covers SSH sessions."""
        ok = copy_as.copy_to_clipboard(text)
        try:
            # The terminal does not acknowledge OSC 52, so it never changes the result:
            # it is an extra path for remote sessions and terminals that need it.
            self.app.copy_to_clipboard(text)  # type: ignore[attr-defined]
        except Exception:  # logging-ok: expected without a terminal driver (headless tests)
            # No driver (headless test), or the app is shutting down — the system
            # clipboard above already reported its own result.
            logger.debug("copy: OSC 52 path unavailable", exc_info=True)
        return ok
