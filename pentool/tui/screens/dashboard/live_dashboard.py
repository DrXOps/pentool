"""Live dashboard widgets.

Currently a single live widget on the Dashboard: ``ResourceMonitor`` (CPU/RAM
thermometers). The scale is drawn by the shared gauge module
(``pentool.tui.widgets.gauge``) — the same one the module progress bars use;
``_hbar`` / ``_color_by_percent`` remain as names for this module's tests.

Note: the original module also defined an unwired ``LiveDashboardTab`` container
plus TrafficSparkline / BubbleChart / ScanSpeedometer / HeatmapWidget / EventFeed
/ EmergencyStop / MiniSiteMap — none of those were ever mounted anywhere in
production, so they were removed as dead code (2026-08-16).
"""

from __future__ import annotations

from pathlib import Path

import psutil
from textual.app import ComposeResult
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import Static

from pentool.core.logging import get_logger
from pentool.tui.widgets.gauge import color_by_percent as _color_by_percent  # noqa: F401 - re-export for tests
from pentool.tui.widgets.gauge import gauge_markup
from pentool.tui.widgets.gauge import hbar as _hbar  # noqa: F401 - re-export for tests

logger = get_logger(__name__)

# ── Helper functions ───────────────────────────────────────────────────────
# `_hbar` / `_color_by_percent` are the shared gauge implementation imported
# above; the names stay so existing imports keep working.


# ── Resource Monitor ───────────────────────────────────────────────────────


class ResourceMonitor(Widget):
    """CPU + RAM thermometers."""

    DEFAULT_CSS = (Path(__file__).parent / "live_dashboard.tcss").read_text(encoding="utf-8")

    @staticmethod
    def _get_git_branch(root: Path) -> str:
        """Get current git branch name from .git/HEAD."""
        try:
            head = root / ".git" / "HEAD"
            if head.exists():
                ref = head.read_text(encoding="utf-8").strip()
                if ref.startswith("ref: refs/heads/"):
                    return ref[16:]
                # detached HEAD — show short hash
                return ref[:8]
        except Exception as exc:
            # The panel shows "?" instead of a branch — and this is the only case
            # where the project has a git repo but HEAD cannot be read.
            logger.debug("resource monitor: git branch not read: %s", exc)
        return "?"

    def compose(self) -> ComposeResult:
        yield Static("[bold]┌─ RESOURCES ─[/bold]")
        yield Static("", id="res-cpu")
        yield Static("", id="res-ram")
        yield Static("", id="res-extra")
        yield Static("", id="res-version")

    def on_mount(self) -> None:
        # The branch of a source checkout does not change while the app runs, so the
        # one-line `.git/HEAD` read happens once here, not in the 2-second timer.
        root = Path(__file__).resolve().parent.parent.parent.parent.parent
        self._branch = self._get_git_branch(root) if (root / ".git").exists() else ""
        self.set_interval(2.0, self._update)

    def _update(self) -> None:
        # Hidden screens stay mounted (`ContentSwitcher`), so without this guard
        # the resource panel kept polling psutil and repainting itself while the
        # user worked in another module (measured: ~240 ms of work per idle
        # second with the dashboard hidden behind Proxy).
        if not self.display:
            return
        try:
            cpu = psutil.cpu_percent(interval=None)
            mem = psutil.virtual_memory()
            ram = mem.percent

            blink = "" if cpu < 90 else " [bold red]![/bold red]"
            # Same renderer as the module progress gauges: one row here, the
            # dashboard reference the taller module gauges are measured against.
            cpu_line = gauge_markup(cpu, 100, 18, label="CPU") + blink
            ram_line = gauge_markup(ram, 100, 18, label="RAM")

            self.query_one("#res-cpu", Static).update(cpu_line)
            self.query_one("#res-ram", Static).update(ram_line)
            # Extra info: number of process threads
            try:
                import os

                proc = psutil.Process(os.getpid())
                threads = proc.num_threads()
                self.query_one("#res-extra", Static).update(f"[dim]system threads: {threads}[/dim]")
            except Exception as exc:
                # The "system threads" line stays empty — cosmetic on its own,
                # but repeating every 2 s means psutil is broken.
                logger.debug("resource monitor: threads not read: %s", exc)
            # Version info: show dev mode when running from source
            try:
                from pentool import __version__

                if self._branch:
                    self.query_one("#res-version", Static).update(
                        f"[bold green]DEV[/bold green] [bold]{__version__}[/bold] [dim]({self._branch})[/dim]"
                    )
                else:
                    self.query_one("#res-version", Static).update(f"[dim]v{__version__}[/dim]")
            except Exception as exc:
                # The version field stays empty — no version and no DEV mode, and
                # that is the first thing asked for in a bug report.
                logger.debug("resource monitor: version line not drawn: %s", exc)
        except ImportError:
            try:
                self.query_one("#res-cpu", Static).update("[dim]psutil not installed[/dim]")
            except NoMatches as exc:
                # The reason the resource panel is empty is never shown to the user.
                logger.debug("resource monitor: psutil notice not shown: %s", exc)
        except Exception as exc:
            # The whole monitor tick was skipped: the panel shows the previous
            # tick's numbers, as if the system never changes.
            logger.debug("resource monitor: update skipped: %s", exc)
