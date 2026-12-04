"""ResizeHandle — draggable divider between two panels.

Ported back from the TESTTUI experiment (2026-11-30), which fixed what was wrong here:

* **the line is drawn for the whole panel.** `render()` used to return a single "│" for the
  side-by-side divider, so the line filled one row and the rest looked cut off. It now repeats
  the glyph for the widget's height (or width, for a stacked divider);
* **sizes are kept in `fr` equal to cells.** After the first drag the panels become `34fr`,
  `16fr` (sum = row size), so dragging moves in whole cells and the proportions survive a
  window resize. Absolute cells — the old behaviour — fell apart as soon as the terminal was
  resized;
* **quiet drag (`live=False`, the default).** While the pointer moves a dash-dot marker
  follows it, showing where the divider will land; the panels are resized once, on mouse-up. Every layout
  change in Textual costs a full-screen frame (measured ~6900 cells vs a dozen for one line), and
  that is why dragging used to lag and why neighbouring panels visibly reacted on each move;
* **dragging does not select text** (`ALLOW_SELECT = False` + `clear_selection`) and the tooltip
  does not pop up under the pointer mid-drag;
* **keyboard access**: the divider is focusable and moves with ←/→ (↑/↓ for a stacked one),
  Shift moves five cells;
* **`Resized` message** with the final sizes, so a heavy panel can re-lay out its table once the
  gesture is over instead of on every pixel.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from textual import events
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.message import Message
from textual.widget import Widget

from pentool.core.logging import get_logger

logger = get_logger(__name__)

_CSS = (Path(__file__).parent / "resize_handle.tcss").read_text(encoding="utf-8")

Orientation = Literal["vertical", "horizontal"]

#: Dash-dot marker drawn where the divider will land. The digits that used to sit on the line
#: said nothing a user wants to know mid-gesture; a marker that follows the pointer shows the
#: future position directly.
_GHOST_VERTICAL = "┊"
_GHOST_HORIZONTAL = "┄"


def _dash_dot_horizontal(width: int) -> str:
    """`╌╌·`-style pattern across *width* cells."""
    return "".join(_GHOST_HORIZONTAL if index % 3 != 2 else "·" for index in range(max(1, width)))


class ResizeHandle(Widget):
    """Thin divider between two panels; drag it with the mouse or nudge it with keys.

    Example::

        with Horizontal(id="row"):
            with Vertical(id="left", classes="card"):
                ...
            yield ResizeHandle("left", "right")
            with Vertical(id="right", classes="card"):
                ...
    """

    DEFAULT_CSS = _CSS

    can_focus = True
    ALLOW_SELECT = False

    BINDINGS = [
        Binding("left", "nudge(-1)", "Narrower", show=False),
        Binding("right", "nudge(1)", "Wider", show=False),
        Binding("up", "nudge(-1)", "Narrower", show=False),
        Binding("down", "nudge(1)", "Wider", show=False),
        Binding("shift+left", "nudge(-5)", "Narrower", show=False),
        Binding("shift+right", "nudge(5)", "Wider", show=False),
        Binding("shift+up", "nudge(-5)", "Narrower", show=False),
        Binding("shift+down", "nudge(5)", "Wider", show=False),
    ]

    class Resized(Message):
        """The divider moved: new outer sizes of the two panels, in cells."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, handle: "ResizeHandle", left: int, right: int) -> None:
            super().__init__()
            self.handle = handle
            self.left = left
            self.right = right

        @property
        def control(self) -> "ResizeHandle":
            """Lets handlers match by selector: `@on(ResizeHandle.Resized, "#h1")`."""
            return self.handle

    def __init__(
        self,
        left_id: Widget | str,
        right_id: Widget | str,
        vertical: bool = False,
        min_left: int = 8,
        min_right: int = 8,
        *,
        fraction: bool = True,
        live: bool = False,
        thickness: int | None = None,
        **kwargs,
    ) -> None:
        """
        Args:
            left_id / right_id: the panels on either side — widgets or their CSS ids.
            vertical: `True` stacks the panels (horizontal line), `False` puts them side by side.
            min_left / min_right: smallest outer size of a panel, in cells.
            fraction: keep sizes in `fr` (proportional, survives window resize) or in cells.
            live: `True` resizes panels during the drag; `False` (default) moves only the line
                and applies the sizes on mouse-up — much cheaper, and it is what makes dragging
                feel immediate on slow terminals.
            thickness: grab strip in cells; `None` reads `resize_handle_thickness` from config.
        """
        super().__init__(**kwargs)
        self._left_ref = left_id
        self._right_ref = right_id
        self._vertical = bool(vertical)
        self._min_left = max(1, int(min_left))
        self._min_right = max(1, int(min_right))
        self._fraction = fraction
        self._live = live
        self._use_fraction = fraction

        self.tooltip = "Drag to resize"
        if self._vertical:
            self.add_class("-vertical")

        if thickness is None:
            try:
                from pentool.core.config import get_config

                thickness = int(getattr(get_config(), "resize_handle_thickness", 1) or 1)
            except Exception:
                logger.debug("resize handle: thickness not read, using 1", exc_info=True)
                thickness = 1
        strip = max(1, min(3, int(thickness)))
        pad = (strip - 1) // 2
        if self._vertical:
            self.styles.height = strip
            if pad:
                self.styles.padding = (pad, 0)
        else:
            self.styles.width = strip
            if pad:
                self.styles.padding = (0, pad)

        #: Drag state: pointer position, left panel size and the unchanged pair total.
        self._dragging = False
        self._start_pointer = 0
        self._start_left = 0
        self._pair_total = 0
        #: Where the left panel should end up, in cells.
        self._target_left = 0
        self._saved_tooltip = self.tooltip
        #: Dash-dot marker that follows the pointer during a quiet drag.
        self._ghost: Widget | None = None

    # ── Rendering ────────────────────────────────────────────────────────────

    def render(self) -> str:
        """The divider across the whole panel; dash-dot while it is being dragged."""
        if self._vertical:
            width = max(1, self.size.width or 1)
            if self._dragging:
                return _dash_dot_horizontal(width)
            return "─" * width

        height = max(1, self.size.height or 1)
        glyph = "┊" if self._dragging else "│"
        return "\n".join([glyph] * height)

    # ── Mouse ────────────────────────────────────────────────────────────────

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button != 1 or self._dragging:
            return
        panels = self._panels()
        if panels is None:
            return
        left, right = panels
        if not self._pair_is_resizable(left, right):
            # A status/log line that happens to sit next to a panel is not a resize partner:
            # growing it to half the screen is what made the whole layout collapse.
            return
        self._adopt_row()

        self._start_pointer = event.screen_y if self._vertical else event.screen_x
        self._start_left = self._size_of(left)
        self._pair_total = self._start_left + self._size_of(right)
        self._target_left = self._start_left
        self._dragging = True
        self.add_class("-dragging")
        self.capture_mouse()
        try:
            self.screen.clear_selection()
        except Exception:
            # The screen may be closing mid-gesture: the selection stays, the drag does not.
            logger.debug("resize handle: selection not cleared", exc_info=True)
        self._saved_tooltip = self.tooltip
        self.tooltip = None
        self._mount_ghost(event.screen_x, event.screen_y)
        self.refresh()
        event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if not self._dragging:
            return
        pointer = event.screen_y if self._vertical else event.screen_x
        target = self._start_left + (pointer - self._start_pointer)
        if self._live:
            self._move_to(target)
        else:
            self._preview(target)
            self._move_ghost(event.screen_x, event.screen_y)
        event.stop()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if not self._dragging:
            return
        self._dragging = False
        self.remove_class("-dragging")
        self.release_mouse()
        self._drop_ghost()
        if not self._live:
            self._move_to(self._target_left)
        self.tooltip = self._saved_tooltip
        self.refresh()
        self._post_resized()
        event.stop()

    # ── Keyboard ─────────────────────────────────────────────────────────────

    def action_nudge(self, delta: int) -> None:
        """Move the divider by *delta* cells (keys and Shift+keys)."""
        panels = self._panels()
        if panels is None:
            return
        left, right = panels
        self._adopt_row()
        self._start_left = self._size_of(left)
        self._pair_total = self._start_left + self._size_of(right)
        self._move_to(self._start_left + delta)
        self._post_resized()

    # ── State ────────────────────────────────────────────────────────────────

    @property
    def dragging(self) -> bool:
        return self._dragging

    @property
    def live(self) -> bool:
        return self._live

    # ── Persisted split sizes ────────────────────────────────────────────────
    #
    # A sub-tab body is mounted lazily and dropped when the user leaves it, so
    # the split the user dragged was rebuilt at its default 1fr/1fr on return —
    # "the main block collapses when I switch tabs". The weights (the fr values
    # written into the panels) are remembered on the App, which outlives the
    # body, and re-applied when the handle mounts again.

    #: Last weights written into the panels, `(left, right)` in fr units.
    _last_weights: tuple[int, int] | None = None

    def _weights_key(self) -> str:
        try:
            screen_name = type(self.screen).__name__
        except Exception:  # noqa: BLE001  # logging-ok: layout-only, the key is cosmetic
            screen_name = "?"
        return f"{screen_name}:{self.id or hex(id(self))}"

    def _split_store(self) -> dict[str, tuple[int, int]] | None:
        try:
            app = self.app
        except Exception:  # noqa: BLE001  # logging-ok: layout-only, no app in tests
            return None
        store = getattr(app, "_split_weights", None)
        if store is None:
            store = {}
            try:
                app._split_weights = store
            except Exception:  # noqa: BLE001  # logging-ok: layout-only, a hint to the App
                return None
        return store

    def _remember_weights(self) -> None:
        weights = self._last_weights
        if not weights or min(weights) <= 0:
            return
        store = self._split_store()
        if store is None:
            return
        store[self._weights_key()] = weights

    def _restore_weights(self) -> None:
        store = self._split_store()
        if not store:
            return
        weights = store.get(self._weights_key())
        if not weights or min(weights) <= 0:
            return
        panels = self._panels()
        if panels is None:
            return
        left, right = panels
        # fr keeps the ratio when the window is resized.
        self._use_fraction = True
        self._set_size(left, weights[0])
        self._set_size(right, weights[1])
        self._last_weights = weights

    def on_mount(self) -> None:
        self._restore_weights()

    # ── Drag marker ──────────────────────────────────────────────────────────

    def _row_region(self):
        """The row the divider belongs to, in screen coordinates."""
        parent = self.parent
        return parent.region if parent is not None else None

    def _mount_ghost(self, screen_x: int, screen_y: int) -> None:
        """Mount the dash-dot marker that shows where the divider will land.

        The marker must span the whole pair along the divider — a horizontal
        divider gets a full-width dash-dot row, a vertical one a full-height
        column. It used to be built as `1x1` for horizontal dividers, so the
        owner saw a single dash "hidden behind the panels" instead of a line.
        It is also put on the `overlay` layer (the app defines it above the
        content), so the panels it is previewing cannot paint over it.
        """
        from textual.widgets import Static

        region = self._row_region()
        if region is None:
            return
        if self._vertical:
            # The divider is horizontal: one dash-dot row across the whole pair.
            width = max(1, region.width)
            ghost = Static(_dash_dot_horizontal(width), classes="resize-ghost")
            ghost.styles.width = width
            ghost.styles.height = 1
        else:
            # The divider is vertical: one dashed column down the whole pair.
            height = max(1, region.height)
            ghost = Static("\n".join([_GHOST_VERTICAL] * height), classes="resize-ghost")
            ghost.styles.width = 1
            ghost.styles.height = height
        ghost.styles.position = "absolute"
        try:
            # `overlay` is declared on PentoolApp; if a bare Screen is used in
            # tests there is no such layer — the marker still mounts, just in
            # the default layer (where it may be painted over).
            ghost.styles.layer = "overlay"
        except Exception:  # noqa: BLE001 — layer is a rendering nicety
            logger.debug("resize handle: marker layer not set", exc_info=True)
        try:
            self.screen.mount(ghost)
        except Exception:
            logger.debug("resize handle: drag marker not mounted", exc_info=True)
            return
        self._ghost = ghost
        self._move_ghost(screen_x, screen_y)

    def _move_ghost(self, screen_x: int, screen_y: int) -> None:
        """Put the marker under the pointer, inside the row bounds."""
        ghost = self._ghost
        region = self._row_region()
        if ghost is None or region is None:
            return
        try:
            if self._vertical:
                y = max(region.y, min(int(screen_y), region.y + region.height - 1))
                ghost.styles.offset = (region.x, y)
            else:
                x = max(region.x, min(int(screen_x), region.x + region.width - 1))
                ghost.styles.offset = (x, region.y)
        except Exception:
            logger.debug("resize handle: drag marker not moved", exc_info=True)

    def _drop_ghost(self) -> None:
        ghost, self._ghost = self._ghost, None
        if ghost is None:
            return
        try:
            ghost.remove()
        except Exception:
            logger.debug("resize handle: drag marker not removed", exc_info=True)

    # ── Quiet drag ───────────────────────────────────────────────────────────

    def _preview(self, target: int) -> None:
        """Remember the target and repaint one line — no layout change at all."""
        limit = max(self._min_left, self._pair_total - self._min_right)
        self._target_left = max(self._min_left, min(int(target), limit))
        self.refresh()

    # ── Internals ────────────────────────────────────────────────────────────

    def _panels(self) -> tuple[Widget, Widget] | None:
        left = self._resolve(self._left_ref)
        right = self._resolve(self._right_ref)
        if left is None or right is None:
            return None
        return left, right

    def _resolve(self, ref: Widget | str) -> Widget | None:
        if isinstance(ref, Widget):
            return ref if ref.is_mounted else None
        for host in (getattr(self, "screen", None), getattr(self, "app", None)):
            if host is None:
                continue
            try:
                return host.query_one(f"#{ref}", Widget)
            except NoMatches:
                continue
        return None

    def _pair_is_resizable(self, left: Widget, right: Widget) -> bool:
        """Both sides must already be big enough to give at least one cell away."""
        return self._size_of(left) > self._min_left and self._size_of(right) > self._min_right

    def _size_of(self, widget: Widget) -> int:
        """Outer size — with the border, the same cells the user sees."""
        size = widget.outer_size
        return size.height if self._vertical else size.width

    def _adopt_row(self) -> None:
        """Make the divider's pair proportional, whatever units they had before.

        A pair left in absolute cells (`50w`, `120`) stops scaling with the window: once the
        terminal shrinks, the row is wider than it and the layout is clipped from below — that
        was the "main block collapses on resize" report. So both panels are rewritten to `fr`
        equal to their current cells; the ratio between them is exactly what the user sees.
        """
        if not self._fraction or self.parent is None:
            self._use_fraction = False
            return
        panels = self._panels()
        if panels is None:
            self._use_fraction = False
            return
        sizes = [self._size_of(panel) for panel in panels]
        if any(size <= 0 for size in sizes):
            # A hidden pane (detail panel closed) has nothing to proportion: keep cells.
            self._use_fraction = False
            return
        self._use_fraction = True
        for panel, size in zip(panels, sizes):
            self._set_size(panel, size)
        self._last_weights = (sizes[0], sizes[1])
        self._remember_weights()

    def _available(self) -> int:
        """Space the parent actually has along the divider's axis.

        The pair's outer sizes are not it: they include borders/paddings, and when the sum was
        larger than the parent's own size the right panel got more cells than fit — the parent
        overflowed and the layout was clipped from below.
        """
        parent = self.parent
        if parent is None:
            return self._pair_total
        size = parent.size
        available = size.height if self._vertical else size.width
        return int(available) or self._pair_total

    def _move_to(self, new_left: int) -> None:
        panels = self._panels()
        if panels is None:
            return
        left, right = panels
        total = self._available()
        limit = max(self._min_left, total - self._min_right)
        new_left = max(self._min_left, min(int(new_left), limit))
        new_right = max(self._min_right, total - new_left)
        if new_left == self._size_of(left) and new_right == self._size_of(right):
            return
        self._set_size(left, new_left)
        self._set_size(right, new_right)
        self._last_weights = (new_left, new_right)
        self._remember_weights()

    def _set_size(self, widget: Widget, cells: int) -> None:
        value: str | int = f"{int(cells)}fr" if self._use_fraction else int(cells)
        if self._vertical:
            widget.styles.height = value
        else:
            widget.styles.width = value

    def _post_resized(self) -> None:
        panels = self._panels()
        if panels is None:
            return
        left, right = panels
        self.post_message(self.Resized(self, self._size_of(left), self._size_of(right)))
