"""ClipboardButton — the shared half of the copy/paste buttons.

Two buttons (copy, paste) used to be two ad-hoc `ToolbarButton`s whose click only posted
a message; the result appeared as a toast in the corner of the screen, far from where the
user clicked, and the button itself never changed. This class keeps the click, the
confirmation flash, the timer and the compact one-line form in one place; a subclass
provides the icons, the labels and the action.

The whole animation is a class change plus a CSS transition — no per-frame timers, no
full-screen repaint (a Textual layout pass is what made dragging and toggles feel slow).
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Final, Literal

from textual import on
from textual.message import Message
from textual.widgets import Button

from pentool.core.logging import get_logger

logger = get_logger(__name__)

CSS = (Path(__file__).parent / "clipboard_button.tcss").read_text(encoding="utf-8")

ButtonVariant = Literal["default", "primary", "success", "warning", "error"]


class ClipboardButton(Button):
    """A one-line button that performs an action and flashes its result in place.

    A subclass sets `DEFAULT_ICON`/`DEFAULT_DONE_LABEL`/… and overrides `_trigger`:
    do the work, call `show_feedback(ok)` and post its own message.
    """

    DEFAULT_CSS = CSS

    #: How long the confirmation stays. Shorter is missable, longer keeps the button
    #: occupied so a second click feels ignored.
    DEFAULT_FEEDBACK_TIMEOUT: Final = 1.1

    DEFAULT_ICON: ClassVar[str] = "❐"
    DEFAULT_DONE_ICON: ClassVar[str] = "✓"
    DEFAULT_FAIL_ICON: ClassVar[str] = "✗"
    DEFAULT_DONE_LABEL: ClassVar[str] = "Copied"
    DEFAULT_FAIL_LABEL: ClassVar[str] = "Failed"

    def __init__(
        self,
        label: str = "",
        *,
        icon: str | None = None,
        done_icon: str | None = None,
        fail_icon: str | None = None,
        done_label: str | None = None,
        fail_label: str | None = None,
        feedback_timeout: float | None = None,
        compact: bool = False,
        tooltip: str | None = None,
        variant: ButtonVariant = "default",
        id: str | None = None,
        classes: str = "",
    ) -> None:
        """
        Args:
            label: text next to the icon in the idle state.
            icon / done_icon / fail_icon: glyphs for idle, success and failure. A
                terminal without Unicode support can pass an ASCII variant.
            done_label / fail_label: words for success and failure.
            feedback_timeout: how long the flash lasts, in seconds.
            compact: one line high and frameless — fits inside a panel title row.
            tooltip: hover hint.
            variant: the ordinary Textual button variant for the idle state.
        """
        idle_icon = self.DEFAULT_ICON if icon is None else icon
        success_icon = self.DEFAULT_DONE_ICON if done_icon is None else done_icon
        failure_icon = self.DEFAULT_FAIL_ICON if fail_icon is None else fail_icon
        success_label = self.DEFAULT_DONE_LABEL if done_label is None else done_label
        failure_label = self.DEFAULT_FAIL_LABEL if fail_label is None else fail_label

        super().__init__(
            label=self.join_icon_label(idle_icon, label),
            id=id,
            classes=classes,
            variant=variant,
            compact=compact,
        )
        self._idle_label = self.join_icon_label(idle_icon, label)
        self._done_text = self.join_icon_label(success_icon, success_label)
        self._fail_text = self.join_icon_label(failure_icon, failure_label)
        self._idle_variant: ButtonVariant = variant
        self._feedback_timeout = self.DEFAULT_FEEDBACK_TIMEOUT if feedback_timeout is None else feedback_timeout
        self._feedback_timer: object | None = None
        if tooltip:
            self.tooltip = tooltip

    # ── feedback ───────────────────────────────────────────────────────────────

    def show_feedback(self, ok: bool = True) -> None:
        """Flash success or failure; a second call restarts the timer."""
        self._stop_feedback_timer()
        self.remove_class("-copied", "-failed")
        self.add_class("-copied" if ok else "-failed")
        self.label = self._done_text if ok else self._fail_text
        self.variant = "success" if ok else "error"
        # The label changed length; a reactive `label` repaints the widget but does not
        # re-measure it, so a compact button would keep its old width and clip the flash.
        self.refresh(layout=True)
        self._feedback_timer = self.set_timer(self._feedback_timeout, self._end_feedback)

    def _end_feedback(self) -> None:
        self._feedback_timer = None
        self.remove_class("-copied", "-failed")
        self.label = self._idle_label
        self.variant = self._idle_variant
        self.refresh(layout=True)

    def _stop_feedback_timer(self) -> None:
        timer = self._feedback_timer
        if timer is not None:
            stop = getattr(timer, "stop", None)
            if callable(stop):
                stop()
            self._feedback_timer = None

    # ── click ──────────────────────────────────────────────────────────────────

    @on(Button.Pressed)
    def _handle_pressed(self, event: Button.Pressed) -> None:
        """The button handles its own press (mouse and Enter/Space).

        The event is stopped: the app receives the subclass message (`CopyButton.Copied`,
        `PasteButton.Pasted`) instead of a bare press, so a screen never has to know which
        widget was clicked.
        """
        if event.button is not self:
            return
        event.stop()
        self._trigger()

    def _trigger(self) -> None:
        """Do the work — implemented by the subclass."""
        raise NotImplementedError

    @staticmethod
    def join_icon_label(icon: str, label: str) -> str:
        """`❐` + `Copy` → `❐ Copy`; an empty half leaves no stray space."""
        if icon and label:
            return f"{icon} {label}"
        return icon or label

    # ── messages ───────────────────────────────────────────────────────────────

    class Feedback(Message):
        """Result of the button's action."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, button: "ClipboardButton", text: str, ok: bool) -> None:
            super().__init__()
            self.button = button
            self.text = text
            self.ok = ok

        @property
        def control(self) -> "ClipboardButton":
            """Lets handlers match by selector: `@on(CopyButton.Copied, "#copy")`."""
            return self.button
