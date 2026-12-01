"""Comparer screen — side-by-side diff of two texts."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import Static, TextArea

from pentool.core.logging import get_logger
from pentool.tui.header import HeaderAction, HeaderSpec
from pentool.tui.hotkeys.defaults import COMPARER_BINDINGS
from pentool.tui.markup import esc
from pentool.tui.mixins.content_clipboard_mixin import ContentClipboardMixin
from pentool.tui.screens.module_screen import ModuleScreen
from pentool.tui.widgets.action_row import action_buttons, action_of
from pentool.tui.widgets.content_panel import ContentPanel
from pentool.tui.widgets.resizable import ResizableColumn, ResizableRow
from pentool.tui.widgets.toolbar_button import ToolbarButton

logger = get_logger(__name__)

_CSS = (Path(__file__).parent / "screen.tcss").read_text(encoding="utf-8")


class ComparerScreen(ContentClipboardMixin, ModuleScreen):
    """Side-by-side text diff with difference highlighting."""

    DEFAULT_CSS = _CSS

    BINDINGS = COMPARER_BINDINGS

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._last_result = None

    #: Header buttons (see `header_spec`) → methods that run them.
    ACTIONS = {
        "compare": "action_compare",
        "load_left": "_header_load_left",
        "load_right": "_header_load_right",
        "copy": "_copy_diff",
        "clear": "action_clear",
    }

    @on(ToolbarButton.Pressed, ".tool-act")
    def _on_tool_action(self, event: ToolbarButton.Pressed) -> None:
        """A button in the tool's own row — same path as the header buttons."""
        self.header_action(action_of(event.button))

    def header_spec(self) -> HeaderSpec:
        return HeaderSpec(
            actions=(
                HeaderAction("compare", "⇄ Compare"),
                HeaderAction("load_left", "↑ Load Left"),
                HeaderAction("load_right", "↑ Load Right"),
                HeaderAction("copy", "📋 Copy Diff"),
                HeaderAction("clear", "🗑 Clear"),
            ),
        )

    def _header_load_left(self) -> None:
        self._load_from_file("left")

    def _header_load_right(self) -> None:
        self._load_from_file("right")

    def compose(self) -> ComposeResult:

        # ── Stat bar ───────────────────────────────────────────────────────────
        with Horizontal(id="cmp-stat-bar"):
            yield from action_buttons(self.header_spec().actions)
            yield Static("[dim]— Press Compare or Ctrl+Enter to diff —[/dim]", id="cmp-stats", markup=True)

        # ── Editor / diff split ────────────────────────────────────────────────
        # One wrapper instead of two hand-placed handles: the column puts a line between
        # the editors and the diff, the row puts one between the two editors. Sizes stay
        # in the screen's .tcss (`#cmp-diff-area` keeps its fixed height).
        with ResizableColumn(id="cmp-work-area"):
            # ── Two TextAreas via ContentPanel ─────────────────────────────────
            with ResizableRow(id="cmp-edit-area"):
                with Vertical(id="cmp-left-col"):
                    yield ContentPanel(
                        "Left",
                        widget_type="textarea",
                        role="compare-input",
                        id="cmp-left-panel",
                        classes="card",
                    )
                with Vertical(id="cmp-right-col"):
                    yield ContentPanel(
                        "Right",
                        widget_type="textarea",
                        role="compare-input",
                        id="cmp-right-panel",
                        classes="card",
                    )

            # ── Diff output ────────────────────────────────────────────────────
            # The diff panel lives inside #cmp-diff-area and carries its own id: two
            # nodes with the same id make query_one("#cmp-diff-area", ContentPanel)
            # raise WrongType instead of returning the node.
            with Vertical(id="cmp-diff-area"):
                yield ContentPanel(
                    "Diff",
                    widget_type="richlog",
                    wrap=False,
                    max_lines=2000,
                    role="diff",
                    id="cmp-diff-panel",
                    classes="card",
                )

    # ── Toolbar ───────────────────────────────────────────────────────────────

    def _load_from_file(self, side: str) -> None:
        from pentool.tui.dialogs.file_selector import FileSelectorDialog, FileSelectorMode

        def _on_path(path: str | None) -> None:
            if not path or not os.path.exists(path):
                return
            self.run_worker(self._load_file_into_panel(path, side), exclusive=False, name="comparer-load-file")

        self.app.push_screen(
            FileSelectorDialog(
                mode=FileSelectorMode.OPEN,
                title=f"Load {side.capitalize()}",
            ),
            _on_path,
        )

    async def _load_file_into_panel(self, path: str, side: str) -> None:
        """Read the chosen file off the UI thread and show it in the side's panel."""
        try:
            text = await asyncio.to_thread(Path(path).read_text, encoding="utf-8", errors="replace")
        except OSError as exc:
            self.err(exc, "Load failed")
            return
        try:
            panel_id = f"cmp-{side}-panel"
            panel = self.query_one(f"#{panel_id}", ContentPanel)
            w = panel.content_widget
            if isinstance(w, TextArea):
                w.load_text(text)
            panel.set_title(os.path.basename(path))
        except Exception as exc:
            self.err(exc, "Load failed")

    def _copy_diff(self) -> None:
        try:
            from pentool.utils.copy_as import copy_to_clipboard

            if self._last_result is None:
                self.notify_user("Run Compare first", severity="warning")
                return
            text = self._last_result.rich_text()
            # Strip markup before copying
            plain = re.sub(r"\[/?[^\]]+\]", "", text)
            if copy_to_clipboard(plain):
                self.notify_user("Diff copied", timeout=2)
        except Exception as exc:
            self.err(exc, "Copy failed")

    # ── Compare ───────────────────────────────────────────────────────────────

    def action_compare(self) -> None:
        """Run the comparison and display the result."""
        try:
            from pentool.api.comparer_api import compare

            left = self.query_one("#cmp-left-panel", ContentPanel).content_widget.text
            right = self.query_one("#cmp-right-panel", ContentPanel).content_widget.text
            result = compare(left, right)
            self._last_result = result
            self._render_result(result)
        except NoMatches as exc:
            # There is no comparison panel in the tree (the screen is still
            # composing) — nothing to read, and Ctrl+Enter does nothing.
            logger.debug("comparer: panel not mounted for compare: %s", exc)
        except Exception as exc:
            self.err(exc, "Compare error")

    def _render_result(self, result) -> None:
        """Render diff to the log and statistics to the stat-bar."""
        try:
            # Stat bar
            s = result.stats
            stat_text = (
                f"[green]+{s.added_lines} added[/green]   "
                f"[red]-{s.removed_lines} removed[/red]   "
                f"[yellow]~{s.changed_lines} changed[/yellow]   "
                f"[dim]={s.equal_lines} equal[/dim]   "
                f"[cyan]Similarity: {s.similarity_pct}%[/cyan]   "
                f"[dim]Left: {s.total_left} lines  Right: {s.total_right} lines[/dim]"
            )
            self.query_one("#cmp-stats", Static).update(stat_text)

            # Diff log
            log = self.query_one("#cmp-diff-panel", ContentPanel).content_widget
            log.clear()
            for dl in result.lines:
                if dl.tag == "equal":
                    # Show only a few context lines around changes
                    log.write(f"[dim]  {esc(dl.left[:120])}[/dim]")
                elif dl.tag == "insert":
                    log.write(f"[green]+ {esc(dl.right[:120])}[/green]")
                elif dl.tag == "delete":
                    log.write(f"[red]- {esc(dl.left[:120])}[/red]")
                elif dl.tag == "replace":
                    log.write(f"[red]- {esc(dl.left[:120])}[/red]")
                    log.write(f"[green]+ {esc(dl.right[:120])}[/green]")
        except Exception as exc:
            logger.debug("_render_result: %s", exc)

    # ── Clear ─────────────────────────────────────────────────────────────────

    def action_clear(self) -> None:
        try:
            for panel_id in ("cmp-left-panel", "cmp-right-panel"):
                panel = self.query_one(f"#{panel_id}", ContentPanel)
                w = panel.content_widget
                if isinstance(w, TextArea):
                    w.load_text("")
                panel.set_title({"cmp-left-panel": "Left", "cmp-right-panel": "Right"}[panel_id])
            self.query_one("#cmp-diff-panel", ContentPanel).clear_content()
            self.query_one("#cmp-stats", Static).update("[dim]— Press Compare or Ctrl+Enter to diff —[/dim]")
            self._last_result = None
        except NoMatches as exc:
            # The clear did not reach every panel: the previous diff stays on
            # screen even though the button was pressed. Panel not in the tree.
            logger.debug("comparer: panel not mounted for clear: %s", exc)

    # ── Public API (loading from other modules) ───────────────────────────────

    def load_left(self, text: str, label: str = "Left") -> None:
        try:
            panel = self.query_one("#cmp-left-panel", ContentPanel)
            w = panel.content_widget
            if isinstance(w, TextArea):
                w.load_text(text)
            panel.set_title(label)
        except Exception:
            # The text never reached the left panel: there is nothing to compare,
            # while the user believes the data has been loaded.
            logger.warning("load_left: text not shown", exc_info=True)

    def load_right(self, text: str, label: str = "Right") -> None:
        try:
            panel = self.query_one("#cmp-right-panel", ContentPanel)
            w = panel.content_widget
            if isinstance(w, TextArea):
                w.load_text(text)
            panel.set_title(label)
        except Exception:
            # The text never reached the right panel — same as on the left.
            logger.warning("load_right: text not shown", exc_info=True)

    def load_smart(self, text: str, label: str = "") -> None:
        try:
            left_panel = self.query_one("#cmp-left-panel", ContentPanel)
            left_text = left_panel.content_widget.text
            if not left_text.strip():
                self.load_left(text, label or "Left")
            else:
                self.load_right(text, label or "Right")
        except Exception:
            # Could not even tell whether the left panel is free: the side for
            # the comparison was picked at random.
            logger.warning("load_smart: side not resolved", exc_info=True)
