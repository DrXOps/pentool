"""DiffPanel — side/bottom-agnostic panel that shows a unified diff between
two text snapshots (e.g. Repeater's "last sent" request vs. the current
editor content). Reuses the same compare() engine as the Comparer module so
the diff wording/coloring stays consistent across the app.
"""

from __future__ import annotations

from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.css.query import NoMatches
from textual.message import Message
from textual.widget import Widget
from textual.widgets import RichLog, Static

from pentool.core.logging import get_logger
from pentool.tui.markup import esc

_CSS = (Path(__file__).parent / "diff_panel.tcss").read_text(encoding="utf-8")

logger = get_logger(__name__)


class DiffPanel(Widget):
    """Collapsible panel rendering a unified-style diff of two texts.

    Carries its own Req/Resp target: the Repeater compares both the request
    ("what I am about to send" vs. the last sent text) and the response ("how the
    new answer differs from the previous one"). The owner asked for the response
    side explicitly — the panel used to show only the request diff.
    """

    DEFAULT_CSS = _CSS

    class TargetChanged(Message):
        """The Req/Resp toggle was clicked; the owner has to rebuild the diff."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._target: str = "request"

    @property
    def target(self) -> str:
        """``"request"`` or ``"response"`` — what the panel currently compares."""
        # `getattr`: a bare instance in a unit test never ran __init__.
        return getattr(self, "_target", "request")

    def compose(self) -> ComposeResult:
        with Horizontal(id="diff-header"):
            yield Static("Diff vs. last sent", id="diff-panel-title", classes="panel-title")
            yield Static("Req", id="diff-target-toggle", classes="diff-target-req")
        yield RichLog(id="diff-panel-log", highlight=True, markup=True, wrap=False, max_lines=2000)

    def toggle_target(self) -> str:
        """Flip Req/Resp, tell the screen, and return the new target."""
        self._target = "response" if self.target == "request" else "request"
        self._apply_target_label()
        self.post_message(self.TargetChanged())
        return self._target

    def _apply_target_label(self) -> None:
        try:
            toggle = self.query_one("#diff-target-toggle", Static)
            toggle.update("Req" if self.target == "request" else "Resp")
            toggle.remove_class("diff-target-req", "diff-target-resp")
            toggle.add_class(f"diff-target-{'req' if self.target == 'request' else 'resp'}")
        except NoMatches:
            logger.debug("DiffPanel: target label not updated", exc_info=True)

    def on_click(self, event) -> None:
        if getattr(event.widget, "id", None) == "diff-target-toggle":
            self.toggle_target()

    def _title(self, stats: object, target: str) -> str:
        name = "request" if target == "request" else "response"
        return (
            f"Diff: {name}  [green]+{stats.added_lines}[/green] "
            f"[red]-{stats.removed_lines}[/red] [yellow]~{stats.changed_lines}[/yellow]"
        )

    def show_note(self, note: str) -> None:
        """Show a one-line explanation instead of a diff (no baseline yet)."""
        try:
            self.query_one("#diff-panel-log", RichLog).clear()
            self.query_one("#diff-panel-title", Static).update(f"[dim]{esc(note)}[/dim]")
        except NoMatches:
            logger.debug("DiffPanel.show_note: %s", note)

    def show_diff(self, old_text: str, new_text: str, *, target: str | None = None) -> None:
        """Render a diff of old_text -> new_text for the panel's target side."""
        if target is not None:
            self._target = target
            self._apply_target_label()
        try:
            from pentool.api.comparer_api import compare

            result = compare(old_text or "", new_text or "")
            log = self.query_one("#diff-panel-log", RichLog)
            log.clear()
            for dl in result.lines:
                if dl.tag == "equal":
                    log.write(f"[dim]  {esc(dl.left[:200])}[/dim]")
                elif dl.tag == "insert":
                    log.write(f"[green]+ {esc(dl.right[:200])}[/green]")
                elif dl.tag == "delete":
                    log.write(f"[red]- {esc(dl.left[:200])}[/red]")
                elif dl.tag == "replace":
                    log.write(f"[red]- {esc(dl.left[:200])}[/red]")
                    log.write(f"[green]+ {esc(dl.right[:200])}[/green]")
            self.query_one("#diff-panel-title", Static).update(self._title(result.stats, self.target))
        except Exception as exc:
            logger.debug("DiffPanel.show_diff: %s", exc)

    def clear(self) -> None:
        try:
            self.query_one("#diff-panel-log", RichLog).clear()
            self.query_one("#diff-panel-title", Static).update("Diff vs. last sent")
        except NoMatches as exc:
            # The panel keeps the diff from the previous request: "Diff vs. last
            # sent" would show a mismatch against somebody else's request.
            logger.debug("DiffPanel.clear: %s", exc)

    def toggle(self) -> bool:
        """Toggle visibility. Returns the new visible state."""
        visible = "-visible" in self.classes
        if visible:
            self.remove_class("-visible")
        else:
            self.add_class("-visible")
        return not visible
