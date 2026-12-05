"""DiffPanel — a panel that shows unified diffs of one or more text snapshots.

The Repeater uses it to compare both sides of a send: "what I am about to send" vs.
the last sent request, and the current response vs. the previous answer. Showing both
sections in one panel is what the owner asked for — the earlier Req/Resp toggle looked
like "the diff only works for the request".
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from textual.app import ComposeResult
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import RichLog, Static

from pentool.core.logging import get_logger
from pentool.tui.markup import esc

_CSS = (Path(__file__).parent / "diff_panel.tcss").read_text(encoding="utf-8")

logger = get_logger(__name__)

Section = tuple[str, str | None, str]


class DiffPanel(Widget):
    """Collapsible panel rendering unified-style diffs of the given sections."""

    DEFAULT_CSS = _CSS

    def compose(self) -> ComposeResult:
        yield Static("Diff vs. last sent", id="diff-panel-title", classes="panel-title")
        yield RichLog(id="diff-panel-log", highlight=True, markup=True, wrap=False, max_lines=2000)

    def show_sections(self, sections: Sequence[Section]) -> None:
        """Render ``(name, old, new)`` sections one after another.

        ``old is None`` means "there is no baseline yet": the section prints a hint
        instead of the whole text as insertions (a first-time response is not a diff).
        """
        try:
            from pentool.api.comparer_api import compare

            log = self.query_one("#diff-panel-log", RichLog)
            log.clear()
            added = removed = changed = 0
            for name, old_text, new_text in sections:
                log.write(f"[bold]── {name} ──[/bold]")
                if old_text is None:
                    log.write("[dim]   no previous answer yet — send the request again to compare[/dim]")
                    continue
                result = compare(old_text or "", new_text or "")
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
                stats = result.stats
                added += stats.added_lines
                removed += stats.removed_lines
                changed += stats.changed_lines
                log.write("")
            self.query_one("#diff-panel-title", Static).update(
                f"Diff vs. last sent  [green]+{added}[/green] [red]-{removed}[/red] [yellow]~{changed}[/yellow]"
            )
        except Exception as exc:
            logger.debug("DiffPanel.show_sections: %s", exc)

    def show_diff(self, old_text: str, new_text: str, *, target: str | None = None) -> None:
        """Single-section form (kept for callers that only have one side)."""
        self.show_sections([(target or "request", old_text, new_text)])

    def show_note(self, note: str) -> None:
        """Show a one-line explanation instead of a diff (no baseline yet)."""
        try:
            self.query_one("#diff-panel-log", RichLog).clear()
            self.query_one("#diff-panel-title", Static).update(f"[dim]{esc(note)}[/dim]")
        except NoMatches:
            logger.debug("DiffPanel.show_note: %s", note)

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
