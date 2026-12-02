"""ToolbarButton — unified flat button for toolbars across all screens."""

from __future__ import annotations

from pathlib import Path

from rich.cells import cell_len
from textual.message import Message
from textual.widgets import Static

_CSS = (Path(__file__).parent / "toolbar_button.tcss").read_text(encoding="utf-8")


class ToolbarButton(Static):
    """Flat toolbar button — no border, height 1.

    CSS classes:
        .active   — green color (enabled / active)
        .inactive — red color (disabled)
        .disabled — grey color, click is ignored
        .warn     — orange color (warning)
        .sending  — yellow color (waiting for response)
    """

    DEFAULT_CSS = _CSS

    #: Set by the module header: which screen action / sub-tab this button
    #: stands for. Kept as plain attributes so one widget class serves both
    #: the fixed toolbar slots and the header's recycled slots.
    data_action: str = ""
    data_tab: str = ""

    class Pressed(Message):
        """Button press message."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, button: "ToolbarButton") -> None:
            super().__init__()
            self.button = button

        @property
        def control(self) -> "ToolbarButton":
            """Allows @on(ToolbarButton.Pressed, "#btn-id") CSS selector."""
            return self.button

    def __init__(
        self,
        label: str,
        btn_id: str,
        classes: str = "",
        tooltip: str | None = None,
        variant: str = "default",
    ) -> None:
        super().__init__(label, id=btn_id, classes=classes)
        self._label = label
        self._disabled = "disabled" in classes.split()
        #: Current label while the tick shows, and whether the tick is on screen.
        self._label_before = label
        self._feedback_active = False
        self._apply_variant(variant)
        if tooltip:
            self.tooltip = tooltip

    def _apply_variant(self, variant: str) -> None:
        """Semantic colouring of the button (PRO modules pass `variant=`).

        The classes are written as literals rather than built from an f-string:
        the `check_tui_css.py` gate checks every `.tcss` class against literals
        in Python, and a built name is rightly considered "unused" by it.
        """
        if variant == "success":
            self.add_class("variant-success")
        elif variant == "warning":
            self.add_class("variant-warning")
        elif variant == "error":
            self.add_class("variant-error")

    @property
    def label(self) -> str:
        return self._label

    @label.setter
    def label(self, value: str) -> None:
        if self._feedback_active and value != self._label:
            # Start -> Pause, "AI: ON" -> "AI: OFF": the screen's new text must survive
            # the tick, so the feedback ends here instead of restoring the old label.
            self._cancel_press_feedback()
        self._label = value
        self.update(value)

    @property
    def disabled(self) -> bool:
        return self._disabled

    @disabled.setter
    def disabled(self, value: bool) -> None:
        # Assigning the same value must not touch the CSS class: `add_class` with
        # `update=True` re-runs the whole stylesheet pass, and the module header
        # assigns `disabled` to ~19 slots on every redraw (twice during startup).
        if value == self._disabled and self.has_class("disabled") == bool(value):
            return
        self._disabled = value
        if value:
            self.add_class("disabled")
        else:
            self.remove_class("disabled")

    def on_click(self) -> None:
        """Posts Pressed only if the button is not disabled."""
        if not self._disabled:
            self.post_message(self.Pressed(self))

    # ── press feedback ─────────────────────────────────────────────────────────

    #: A subclass may turn the tick on; the plain toolbar button never shows it (owner
    #: decision 2026-12-02: the confirmation is for the request/response panel buttons).
    PRESS_FEEDBACK_ENABLED = False

    #: How long the confirmation tick stays on the button. A colour flash of 150 ms was
    #: reported as "nothing" — a changed label is read even at a glance.
    PRESS_FEEDBACK = 0.4

    #: What the button shows instead of its label right after a click.
    PRESS_TICK = "✓"

    def on_mouse_down(self) -> None:
        """Show the tick on mouse-down: the feedback belongs to the click, not after it.

        The removal timer is armed only **after the next frame**, not here. A click
        handler can block the event loop for a while — copying to the clipboard spawns a
        subprocess (clip.exe / PowerShell), which easily takes 100–300 ms — and a timer
        armed now would restore the label before the tick was ever painted: the user sees
        no feedback at all. `call_after_refresh` guarantees the tick was on screen at
        least once before its countdown starts.
        """
        if self._disabled or not self.PRESS_FEEDBACK_ENABLED:
            return
        self._start_press_feedback()

    def _start_press_feedback(self) -> None:
        self._stop_press_timer()
        if not self._feedback_active:
            self._label_before = self._label
        self._feedback_active = True
        self.add_class("-confirmed")
        # Same cell width as the label: a one-cell tick would shift the whole toolbar row.
        width = max(1, cell_len(self._label_before))
        self._write_label(self.PRESS_TICK.center(width))
        self.call_after_refresh(self._arm_press_timer)

    def _arm_press_timer(self) -> None:
        self._stop_press_timer()
        self._press_timer = self.set_timer(self.PRESS_FEEDBACK, self._end_press_feedback)

    def _end_press_feedback(self) -> None:
        """Put the real label back (unless the screen already replaced the tick)."""
        self._press_timer = None
        if not self._feedback_active:
            return
        self._feedback_active = False
        self.remove_class("-confirmed")
        self._write_label(self._label_before)

    def _cancel_press_feedback(self) -> None:
        """A screen changed the label mid-feedback: its text wins, no restore afterwards."""
        self._stop_press_timer()
        if not self._feedback_active:
            return
        self._feedback_active = False
        self.remove_class("-confirmed")

    def _stop_press_timer(self) -> None:
        """A second click restarts the tick instead of stacking timers."""
        timer = getattr(self, "_press_timer", None)
        if timer is not None:
            stop = getattr(timer, "stop", None)
            if callable(stop):
                stop()
            self._press_timer = None

    def _write_label(self, value: str) -> None:
        """Set the text without going through the setter (the feedback owns it)."""
        self._label = value
        self.update(value)


class PanelToolbarButton(ToolbarButton):
    """Toolbar button of a request/response panel: shows a ✓ for a moment when pressed.

    The base class deliberately does not: a checkmark on a module-header action or a filter
    toggle reads as "the setting was applied" and was the owner's complaint.
    """

    PRESS_FEEDBACK_ENABLED = True
