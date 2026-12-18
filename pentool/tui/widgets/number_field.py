"""NumberField — a number input with ▲/▼ spinners.

Every numeric setting in the app used to be a plain `Input(type="integer")` plus a manual
`int(...)` at the point of use: no bounds, no step, no keyboard or wheel affordance, and a
typo became an exception in a handler instead of a field that refuses it.

This widget owns the number: the value stays inside `minimum..maximum`, ↑/↓ move by `step`,
PgUp/PgDn by `page_step`, the mouse wheel and the ▲/▼ arrows do the same, and
`NumberField.Changed` fires once per real change — typing, keys and the wheel all report the
same event instead of one per keystroke.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Input, Static

from pentool.core.logging import get_logger

logger = get_logger(__name__)

CSS = (Path(__file__).parent / "number_field.tcss").read_text(encoding="utf-8")


def _parse_int(text: str) -> int | None:
    """Field text → int; thousands separators (spaces, underscores) are tolerated."""
    cleaned = text.strip().replace(" ", "").replace("\u00a0", "").replace("_", "")
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


class _Arrow(Static):
    """One spinner arrow (▲ or ▼); a click steps the field it belongs to."""

    def __init__(self, direction: int) -> None:
        super().__init__(
            "▲" if direction > 0 else "▼",
            classes=f"nf-arrow {'nf-up' if direction > 0 else 'nf-down'}",
        )
        self.direction = direction

    def on_click(self) -> None:
        # The arrow lives inside the field's row, so the owner is found by walking up the
        # tree: the widget then holds no reference to its parent and does not care how
        # deep the row sits inside the field.
        field = next((ancestor for ancestor in self.ancestors if isinstance(ancestor, NumberField)), None)
        if field is not None:
            field.step(self.direction)


class NumberField(Vertical):
    """A number field with a step: ↑/↓, PgUp/PgDn, wheel and clickable ▲/▼.

    Example::

        yield NumberField("Threads", value=5, minimum=1, maximum=200, compact=True)

        @on(NumberField.Changed)
        def _changed(self, event: NumberField.Changed) -> None:
            self.log.info("threads = %d", event.value)
    """

    DEFAULT_CSS = CSS

    #: Keys work while the focus is inside the field. No priority is needed: the focused
    #: `Input` gets ↑/↓ first and does not consume them, so the event reaches this widget.
    BINDINGS = [
        Binding("up", "increase", "More", show=False),
        Binding("down", "decrease", "Less", show=False),
        Binding("pageup", "increase_page", "More ×10", show=False),
        Binding("pagedown", "decrease_page", "Less ×10", show=False),
        Binding("escape", "leave_field", "Leave the field", show=False),
    ]

    class Changed(Message):
        """The value changed — by typing, keys or the wheel."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, number_field: "NumberField", value: int) -> None:
            super().__init__()
            self.number_field = number_field
            self.value = value

        @property
        def control(self) -> "NumberField":
            """Lets handlers match by selector: `@on(NumberField.Changed, "#threads")`."""
            return self.number_field

    def __init__(
        self,
        label: str | None = None,
        *,
        value: int = 0,
        minimum: int | None = None,
        maximum: int | None = None,
        step: int = 1,
        page_step: int | None = None,
        placeholder: str = "0",
        compact: bool = False,
        actions: Sequence[Widget] = (),
        id: str | None = None,
        classes: str = "",
    ) -> None:
        """
        Args:
            label: optional caption above the field.
            value: starting value (clamped to the bounds).
            minimum / maximum: bounds; `None` leaves the side unbounded.
            step: increment for ↑/↓ and for the arrows.
            page_step: increment for PgUp/PgDn; `step * 10` by default.
            placeholder: hint shown in an empty field.
            compact: one line high, no caption — for dense rows.
            actions: extra widgets inside the field row, right of the arrows
                (copy/paste icons and the like).
        """
        super().__init__(id=id, classes=classes)
        self._label = label
        self._minimum = minimum
        self._maximum = maximum
        self._step = max(1, abs(int(step)))
        self._page_step = abs(int(page_step)) if page_step is not None else self._step * 10
        self._value = self._clamp(int(value))
        self._placeholder = placeholder
        self._actions = list(actions)
        #: Recursion guard: the widget writes into the Input itself, and that write must
        #: not be mistaken for user input.
        self._syncing = False
        if compact:
            self.add_class("-compact")

    # ── state ──────────────────────────────────────────────────────────────────

    @property
    def value(self) -> int:
        """Current value (always inside the bounds)."""
        return self._value

    @value.setter
    def value(self, value: int) -> None:
        self.set_value(value)

    @property
    def minimum(self) -> int | None:
        return self._minimum

    @property
    def maximum(self) -> int | None:
        return self._maximum

    def set_value(self, value: int | str, *, notify: bool = True) -> None:
        """Write a value, clamping it to the bounds.

        `notify=False` is for normalising what is already written: the value did not
        change, so nobody needs a `Changed` event.
        """
        parsed = _parse_int(str(value))
        if parsed is None:
            return
        clamped = self._clamp(parsed)
        changed = clamped != self._value
        self._value = clamped
        self._write_input(clamped)
        self._refresh_arrows()
        if changed and notify:
            self.post_message(self.Changed(self, clamped))

    def step(self, delta: int) -> None:
        """Move the value by *delta*, respecting the bounds."""
        self.set_value(self._value + int(delta))

    # ── key actions ────────────────────────────────────────────────────────────

    def action_increase(self) -> None:
        self.step(self._step)

    def action_decrease(self) -> None:
        self.step(-self._step)

    def action_increase_page(self) -> None:
        self.step(self._page_step)

    def action_decrease_page(self) -> None:
        self.step(-self._page_step)

    def action_leave_field(self) -> None:
        """Esc drops focus.

        While the focus is inside the input, Textual hands keys to it and the app's
        bindings do not fire; Esc returns control without hunting for a place to click.
        """
        self.set_value(self._value, notify=False)
        self.screen.set_focus(None)

    # ── composition ────────────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        # No caption in the compact form: the row it sits in already says what the number
        # is ("Threads:", "Port:"), and a second label would take a line away.
        if self._label and not self.has_class("-compact"):
            yield Static(self._label, classes="nf-label")
        with Horizontal(classes="nf-row"):
            yield Input(
                str(self._value),
                type="integer",
                placeholder=self._placeholder,
                select_on_focus=True,
                classes="nf-input",
                compact=True,
            )
            yield _Arrow(1)
            yield _Arrow(-1)
            for action in self._actions:
                yield action

    def on_mount(self) -> None:
        self._refresh_arrows()

    # ── input events ───────────────────────────────────────────────────────────

    @on(Input.Changed, ".nf-input")
    def _on_input_changed(self, event: Input.Changed) -> None:
        """The user typed: accept any whole number inside the bounds."""
        if self._syncing:
            return
        parsed = _parse_int(event.value)
        if parsed is None:
            return  # an intermediate state while typing: empty, "-", junk
        clamped = self._clamp(parsed)
        if clamped == self._value:
            self._refresh_arrows()
            return
        self._value = clamped
        self._refresh_arrows()
        self.post_message(self.Changed(self, clamped))

    @on(Input.Submitted, ".nf-input")
    def _on_input_submitted(self) -> None:
        """Enter normalises the text to the canonical number."""
        self.set_value(self._value, notify=False)

    @on(Input.Blurred, ".nf-input")
    def _on_input_blurred(self) -> None:
        """Leaving the field normalises too (after "0012", for instance)."""
        self.set_value(self._value, notify=False)

    @on(events.MouseScrollUp)
    def _on_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.stop()
        self.step(self._step)

    @on(events.MouseScrollDown)
    def _on_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.stop()
        self.step(-self._step)

    # ── internals ──────────────────────────────────────────────────────────────

    def _clamp(self, value: int) -> int:
        if self._minimum is not None and value < self._minimum:
            return self._minimum
        if self._maximum is not None and value > self._maximum:
            return self._maximum
        return value

    def _write_input(self, value: int) -> None:
        """Show the value in the input without counting it as user input."""
        text = str(value)
        try:
            input_widget = self.query_one(".nf-input", Input)
        except NoMatches as exc:
            # Called before the widget is composed: not an error, just nothing to paint.
            logger.debug("number field: input not composed yet: %s", exc)
            return
        if input_widget.value == text:
            return
        self._syncing = True
        try:
            input_widget.value = text
            input_widget.cursor_position = len(text)
        finally:
            self._syncing = False

    def _refresh_arrows(self) -> None:
        """Dim an arrow when stepping that way is impossible."""
        at_min = self._minimum is not None and self._value <= self._minimum
        at_max = self._maximum is not None and self._value >= self._maximum
        try:
            arrows = list(self.query(".nf-arrow"))
        except NoMatches as exc:
            logger.debug("number field: arrows not composed yet: %s", exc)
            return
        for arrow in arrows:
            disabled = at_min if arrow.has_class("nf-down") else at_max
            if disabled:
                arrow.add_class("-off")
            else:
                arrow.remove_class("-off")
