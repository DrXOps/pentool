"""ToolbarButton — unified flat button for toolbars across all screens."""

from __future__ import annotations

from pathlib import Path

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

    # ── press animation ────────────────────────────────────────────────────────

    #: How long the button stays visually "pressed". Short enough to read as feedback
    #: on the click itself, long enough to be noticed on a 60 Hz terminal.
    PRESS_FEEDBACK = 0.12

    def on_mouse_down(self) -> None:
        """Flash on mouse-down: the feedback must come with the click, not after it.

        The colour change is a class swap plus a CSS transition — no timer per frame and
        no layout pass (the widget's size does not change, only its background).
        """
        if self._disabled:
            return
        self._stop_press_timer()
        self.add_class("-pressed")
        self._press_timer = self.set_timer(self.PRESS_FEEDBACK, self._end_press_feedback)

    def _end_press_feedback(self) -> None:
        self._press_timer = None
        self.remove_class("-pressed")

    def _stop_press_timer(self) -> None:
        """A second click restarts the flash instead of stacking timers."""
        timer = getattr(self, "_press_timer", None)
        if timer is not None:
            stop = getattr(timer, "stop", None)
            if callable(stop):
                stop()
            self._press_timer = None
