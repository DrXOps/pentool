"""The one gauge renderer for the whole TUI.

The dashboard has drawn CPU/RAM as a scale of ``█``/``░`` blocks coloured by
the percentage since the first release (``live_dashboard._hbar``), and two
more copies of the same drawing lived in the dashboard (threat meter) and the
sequencer (entropy). The module progress bars (Intruder, Recon, Scanner) used
Textual's ``ProgressBar`` instead, which looks nothing like it.

This module is the single place that draws a scale:

* :func:`hbar` — the blocks (no markup);
* :func:`color_by_percent` — the colour for a value;
* :func:`gauge_markup` — blocks + colour + the percent caption, as Rich markup;
* :class:`GaugeBar` — a ``Static`` widget holding ``value``/``total`` that
  redraws itself when the terminal is resized.

The look is identical everywhere. **Height is the only deliberate difference
between places**: the dashboard draws its CPU/RAM scale as a full-height
single row (``█``/``░``), while a module gauge is one row whose blocks fill
only the lower half of the cell (``▄``/``▁``, ``slim=True``) — half the height
of the dashboard bar, as the owner asked. The width always comes from the
current region.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from textual.widgets import Static

_CSS = (Path(__file__).parent / "gauge.tcss").read_text(encoding="utf-8")

#: The two characters of the full-height scale: filled and empty.
FILLED = "█"
EMPTY = "░"

#: The half-height scale: blocks that fill only the lower half of a text row.
#: A slim gauge is one row tall like the dashboard's, but reads as half the
#: height (owner: "twice as low as in the dashboard").
HALF_FILLED = "▄"
HALF_EMPTY = "▁"

#: Width used before the widget has been laid out (or outside a TUI).
DEFAULT_WIDTH = 20

#: The module progress gauge: one text row whose blocks fill the lower half of
#: the cell — half the height of the dashboard's full-row CPU/RAM scale.
MODULE_GAUGE_HEIGHT = 1
MODULE_GAUGE_SLIM = True

#: Characters reserved for the " 100%" caption to the right of the bar.
_CAPTION_WIDTH = 5


def percent_of(value: float, max_val: float) -> float:
    """*value* as 0..100 of *max_val*; ``max_val`` <= 0 means "nothing filled"."""
    if not max_val or max_val <= 0:
        return 0.0
    return max(0.0, min(100.0, float(value) / float(max_val) * 100.0))


def hbar(value: float, max_val: float = 100.0, width: int = DEFAULT_WIDTH, *, slim: bool = False) -> str:
    """The scale itself: ``width`` characters, filled part first.

    ``slim=True`` uses the half-height blocks (``▄``/``▁``): the same scale,
    drawn in the lower half of the text row.
    """
    width = max(0, int(width))
    filled = int(percent_of(value, max_val) / 100.0 * width)
    filled_char, empty_char = (HALF_FILLED, HALF_EMPTY) if slim else (FILLED, EMPTY)
    return filled_char * filled + empty_char * (width - filled)


def color_by_percent(pct: float, *, invert: bool = False) -> str:
    """Colour for a gauge value.

    The default scale is for resources: the fuller the bar, the worse
    (green -> yellow -> red). ``invert=True`` is for progress bars, where a
    fuller bar means more done: the bar never turns red at 80-100 %, a nearly
    finished job must not look like an alarm.
    """
    if invert:
        return "yellow" if pct < 50 else "green"
    if pct < 50:
        return "green"
    if pct < 80:
        return "yellow"
    return "red"


def gauge_markup(
    value: float,
    max_val: float = 100.0,
    width: int = DEFAULT_WIDTH,
    *,
    invert: bool = False,
    label: str = "",
    show_percent: bool = True,
    slim: bool = False,
) -> str:
    """Blocks + colour + caption as Rich markup, exactly like the CPU line.

    Returns ``[green]████░░░░[/green] [bold]43%[/bold]`` (plus ``label + " "``
    in front and/or the caption omitted on request). ``slim=True`` uses the
    half-height blocks (``▄``/``▁``).
    """
    pct = percent_of(value, max_val)
    color = color_by_percent(pct, invert=invert)
    text = f"[{color}]{hbar(value, max_val, width, slim=slim)}[/{color}]"
    if show_percent:
        text += f" [bold]{pct:.0f}%[/bold]"
    if label:
        text = f"{label} {text}"
    return text


class GaugeBar(Static):
    """A progress gauge drawn like the dashboard CPU scale.

    Progress-bar API kept deliberately close to the widget it replaces:
    ``progress``/``total`` properties, :meth:`set_progress`, :meth:`advance`
    and :meth:`reset`. ``GaugeBar`` itself is the source of truth for the
    value and redraws from it, so the text can never disagree with the state.

    Args:
        total: full scale (100 = percent).
        value: current position, clamped to 0..total.
        label: caption in front of the blocks ("CPU " in the dashboard).
        show_percent: draw the `` 43%`` caption after the bar.
        invert: progress semantics (more done = green, never red).
        height: exact number of rows; ``None`` follows the widget's height.
        slim: draw the half-height blocks (``▄``/``▁``) in one row — the
            module progress gauge, half the height of the dashboard scale.
    """

    DEFAULT_CSS = _CSS

    def __init__(
        self,
        *,
        total: float = 100.0,
        value: float = 0.0,
        label: str = "",
        show_percent: bool = True,
        invert: bool = True,
        height: int | None = None,
        slim: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__("", **kwargs)
        self._total = float(total) if float(total) > 0 else 100.0
        self._value = max(0.0, min(self._total, float(value)))
        self._label = str(label)
        self._show_percent = bool(show_percent)
        self._invert = bool(invert)
        self._slim = bool(slim)
        # A slim gauge is one row of half-height blocks: stacking them would
        # make a full-height bar again, so the height is clamped to one row.
        self._rows = 1 if self._slim else (max(1, int(height)) if height else None)
        if self._rows is not None:
            self.styles.height = self._rows
        self._paint()

    # ── progress state (ProgressBar-compatible) ───────────────────────

    @property
    def progress(self) -> float:
        return self._value

    @progress.setter
    def progress(self, value: float) -> None:
        self._value = max(0.0, min(self._total, float(value)))
        self._paint()

    @property
    def total(self) -> float:
        return self._total

    @total.setter
    def total(self, value: float) -> None:
        self._total = float(value) if float(value) > 0 else 1.0
        if self._value > self._total:
            self._value = self._total
        self._paint()

    def set_progress(self, done: float, total: float | None = None) -> None:
        """Move the gauge to *done* of *total* (total unchanged when omitted)."""
        if total is not None:
            self._total = float(total) if float(total) > 0 else 1.0
        self._value = max(0.0, min(self._total, float(done)))
        self._paint()

    def advance(self, delta: float) -> None:
        self.set_progress(self._value + float(delta))

    def reset(self, total: float | None = None) -> None:
        """Back to zero (optionally with a new scale)."""
        if total is not None:
            self._total = float(total) if float(total) > 0 else 100.0
        self._value = 0.0
        self._paint()

    # ── rendering ─────────────────────────────────────────────────────

    def on_resize(self, event: Any = None) -> None:  # noqa: ANN401 — Textual passes Resize
        """The bar width follows the region: recompute the blocks."""
        self._paint()

    @property
    def rows(self) -> int:
        """How many rows of blocks this gauge draws right now."""
        if self._rows is not None:
            return self._rows
        try:
            height = int(self.size.height or 0)
        except Exception:  # noqa: BLE001 — widget not laid out yet
            height = 0
        return max(1, height)

    def _bar_width(self) -> int:
        try:
            available = int(self.size.width or 0)
        except Exception:  # noqa: BLE001 — widget not laid out yet
            available = 0
        reserved = (len(self._label) + 1 if self._label else 0) + (_CAPTION_WIDTH if self._show_percent else 0)
        if available <= 0:
            return DEFAULT_WIDTH
        return max(1, available - reserved)

    def _paint(self) -> None:
        width = self._bar_width()
        pct = percent_of(self._value, self._total)
        color = color_by_percent(pct, invert=self._invert)
        blocks = hbar(self._value, self._total, width, slim=self._slim)
        prefix = f"{self._label} " if self._label else ""
        caption = f"{pct:.0f}%" if self._show_percent else ""
        bar = f"[{color}]{blocks}[/{color}]"
        # A taller gauge is the same scale drawn over several rows (like a CPU
        # meter): the blocks repeat, the caption is written once, on the first
        # row, and the remaining rows pad it out so the bars line up.
        lines = []
        for row in range(self.rows):
            if row == 0:
                lines.append(f"{prefix}{bar}" + (f" [bold]{caption}[/bold]" if caption else ""))
            else:
                pad = " " * (len(caption) + 1) if caption else ""
                lines.append(f"{' ' * len(prefix)}{bar}{pad}")
        self.update("\n".join(lines), layout=False)


__all__ = [
    "DEFAULT_WIDTH",
    "EMPTY",
    "FILLED",
    "HALF_EMPTY",
    "HALF_FILLED",
    "MODULE_GAUGE_HEIGHT",
    "MODULE_GAUGE_SLIM",
    "GaugeBar",
    "color_by_percent",
    "gauge_markup",
    "hbar",
    "percent_of",
]
