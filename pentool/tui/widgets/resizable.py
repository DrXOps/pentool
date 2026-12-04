"""ResizableRow / ResizableColumn — a row/column that inserts its own dividers.

Before this, every split layout repeated the same three things by hand: an id on each
panel, a `ResizeHandle("left-id", "right-id", vertical=…, id="…")` between them, and
constants for the gap. Three copies of that knowledge per screen, and the ids had to
stay in sync with compose — a rename silently produced a handle that resized nothing
(its panels are resolved by reference, but the CSS and the tests still looked them up
by id).

The wrapper is a plain `Horizontal`/`Vertical` that inserts the lines itself once its
children are mounted:

    with ResizableRow(min_child=18, ratios=[2, 1]):
        with Vertical(id="table-area", classes="card"): ...
        with Vertical(id="detail-area", classes="card"): ...

What the wrapper guarantees:

* **one handle between every pair of neighbours**, no more: a second mount pass finds
  the lines already in place and does nothing;
* **starter proportions** come from `ratios` (`fr`, so they survive a window resize) and
  are applied only when given: a panel sized `auto` keeps `auto`, and a panel with its own
  size keeps it — that is a decision, not a gap;
* **nested wrappers do not steal each other's handles**: `panels`/`handles` look only at
  direct children;
* **staged mounting works too**: a wrapper mounted empty and filled later (the Scanner tab
  body is built in three passes, because Textual needs a widget in the DOM before it can
  mount into it) installs its dividers when `_install_dividers()` is called explicitly —
  the call is idempotent, so the `on_mount` pass and the later one cannot double them.

The resize *mechanism* stays in `ResizeHandle` (drag, quiet marker, `fraction` sizes,
keyboard) — this module only decides where the lines go.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from textual.containers import Horizontal, Vertical
from textual.css.scalar import Unit
from textual.widget import Widget

from pentool.core.logging import get_logger
from pentool.tui.widgets.resize_handle import ResizeHandle

logger = get_logger(__name__)

CSS = (Path(__file__).parent / "resizable.tcss").read_text(encoding="utf-8")


class _Resizable:
    """Shared part of the wrappers: divider insertion and starter proportions."""

    #: `True` for a stacked wrapper (horizontal lines), `False` for side-by-side.
    _stacked: bool = False

    def _setup(
        self,
        *,
        min_child: int,
        thickness: int | None,
        ratios: Sequence[float] | None,
        live: bool,
    ) -> None:
        self._min_child = max(1, int(min_child))
        self._thickness = thickness
        self._ratios = list(ratios or ())
        self._live = live

    # ── assembly ───────────────────────────────────────────────────────────────

    def _install_dividers(self: Widget) -> None:
        """Give the children their starter sizes and put a line between every pair.

        Called from `on_mount`: the children of the `with` block are mounted by then, so
        `mount(before=…)` lands the line exactly where it belongs. Idempotent: a second
        call (a re-mount, a test) finds the lines already in place and does nothing —
        inserting them again would raise `DuplicateIds` on the same handle ids.
        """
        if self.handles:
            return
        panels = self.panels
        for index, panel in enumerate(panels):
            self._apply_ratio(panel, index)
        # A split with `fr` children can be squeezed by a short window until one
        # of the panels is a single row ("the main block collapses" when the
        # terminal is resized). Declaring the minimum the divider needs makes the
        # squeeze stop at both panels + the line instead of crushing one of them.
        if panels:
            minimum = 2 * self._min_child + 1
            if self._stacked:
                self.styles.min_height = minimum
            else:
                self.styles.min_width = minimum
        for left, right in zip(panels, panels[1:]):
            handle = ResizeHandle(
                left,
                right,
                vertical=self._stacked,
                min_left=self._min_child,
                min_right=self._min_child,
                thickness=self._thickness,
                live=self._live,
                id=f"handle-{right.id}" if right.id else None,
            )
            self.mount(handle, before=right)
        logger.debug(
            "resizable: %s — %d panels, %d dividers", type(self).__name__, len(panels), max(0, len(panels) - 1)
        )

    def _apply_ratio(self: Widget, panel: Widget, index: int) -> None:
        """Give a panel its share from `ratios`.

        Nothing happens without explicit `ratios`: a panel sized `auto` (a settings row,
        a status line) must keep `auto`, and rewriting it to `1fr` changes the layout the
        screen's own `.tcss` describes. The wrapper places dividers; proportions are only
        its business when the author asked for them.
        """
        if not self._ratios:
            return
        ratio = self._ratios[index] if index < len(self._ratios) else 1.0
        if self._stacked:
            if _is_default_size(panel.styles.height):
                panel.styles.height = f"{ratio:g}fr"
        elif _is_default_size(panel.styles.width):
            panel.styles.width = f"{ratio:g}fr"

    # ── state ──────────────────────────────────────────────────────────────────

    @property
    def panels(self: Widget) -> list[Widget]:
        """The blocks of this row/column, without the dividers."""
        return [child for child in self.children if not isinstance(child, ResizeHandle)]

    @property
    def handles(self: Widget) -> list[ResizeHandle]:
        """Own dividers only — a nested wrapper keeps its own."""
        return [child for child in self.children if isinstance(child, ResizeHandle)]


class ResizableRow(_Resizable, Horizontal):
    """Side-by-side blocks with a vertical divider between each pair.

    Example::

        with ResizableRow(min_child=18, ratios=[2, 1]):
            with Vertical(id="left", classes="card"): ...
            with Vertical(id="right", classes="card"): ...
    """

    DEFAULT_CSS = CSS
    _stacked = False

    def __init__(
        self,
        *children: Widget,
        min_child: int = 18,
        thickness: int | None = None,
        ratios: Sequence[float] | None = None,
        live: bool = False,
        id: str | None = None,
        classes: str = "",
    ) -> None:
        """
        Args:
            children: blocks in order; also accepted through a `with` block, so both
                the composed (`with ResizableRow(): ...`) and the imperative
                (`ResizableRow(a, b, id=...)`) styles work.
            min_child: smallest outer size of any block, in cells (each side of a divider).
            thickness: grab strip in cells; `None` — the configured default.
            ratios: starter shares (`[2, 1]`); `None` — evenly.
            live: `False` (default) resizes on mouse-up, which is what the screen uses:
                a layout change costs a full frame, and dragging that repaints on every
                pointer move visibly lags. `True` is for cheap layouts.
        """
        super().__init__(*children, id=id, classes=classes)
        self._setup(min_child=min_child, thickness=thickness, ratios=ratios, live=live)

    def on_mount(self) -> None:
        self._install_dividers()


class ResizableColumn(_Resizable, Vertical):
    """Stacked blocks with a horizontal divider between each pair.

    Example::

        with ResizableColumn(min_child=6, ratios=[2, 1]):
            with Vertical(id="top"): ...
            with Vertical(id="bottom"): ...
    """

    DEFAULT_CSS = CSS
    _stacked = True

    def __init__(
        self,
        *children: Widget,
        min_child: int = 6,
        thickness: int | None = None,
        ratios: Sequence[float] | None = None,
        live: bool = False,
        id: str | None = None,
        classes: str = "",
    ) -> None:
        """
        Args:
            children: blocks in order; also accepted through a `with` block.
            min_child: smallest outer size of any block, in cells.
            thickness: grab strip in cells; `None` — the configured default.
            ratios: starter shares by height; `None` — evenly.
            live: see `ResizableRow`.
        """
        super().__init__(*children, id=id, classes=classes)
        self._setup(min_child=min_child, thickness=thickness, ratios=ratios, live=live)

    def on_mount(self) -> None:
        self._install_dividers()


def _is_default_size(scalar: object) -> bool:
    """The size was not set explicitly: `auto`, or the default `1fr`.

    Only such panels are divided by `ratios` — a panel with its own size (`20`, `3fr`,
    `50%`) carries a decision the layout author made.
    """
    unit = getattr(scalar, "unit", None)
    if unit is None or unit is Unit.AUTO:
        return True
    return unit is Unit.FRACTION and float(getattr(scalar, "value", 0) or 0) == 1.0
