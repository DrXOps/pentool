"""Recon must not look like a run started on its own.

Owner report (2026-12-02): the Recon module looks like it starts by itself, without Start.
`_set_running_state()` only refreshed the shared header and never touched the flag, so a screen
whose `_recon_active` survived (a run that outlived a remount) kept showing «Pause» and an
enabled Stop with nothing in flight. On top of that, the header redraw on mount ran while the
app was still rebuilding its slots — it was skipped, and the strip kept the previous screen's
buttons.
"""

from __future__ import annotations

from pathlib import Path

import pytest

PRO = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "recon" / "screen.py"

pytestmark = pytest.mark.skipif(not PRO.is_file(), reason="PRO tree not checked out")


def test_the_flag_and_the_header_are_set_together() -> None:
    """`_set_running_state(False)` must clear the flag, not just repaint the strip."""
    source = PRO.read_text(encoding="utf-8")
    start = source.index("    def _set_running_state(")
    body = source[start : start + 700]

    assert "self._recon_active = running" in body, "the flag is not set — the screen keeps its own state"
    assert "self._recon_paused = False" in body


def test_the_header_is_repainted_after_the_module_switch() -> None:
    """On mount and on show the shared header must be redrawn a frame later."""
    source = PRO.read_text(encoding="utf-8")
    mount = source[source.index("    def on_mount(self)") : source.index("    def _start_rename")]
    assert "call_after_refresh(self._refresh_header_now)" in mount, (
        "the header is repainted before the app builds its slots — the fix is lost"
    )
    assert "def on_show(self)" in source, "no repaint when coming back to the module"
    show = source[source.index("    def on_show(self)") : source.index("    def on_show(self)") + 400]
    assert "_refresh_header_now" in show


def test_start_records_the_flag_before_any_worker_runs() -> None:
    """A start that fails to build a runner must leave the screen in the stopped state."""
    source = PRO.read_text(encoding="utf-8")
    start = source[source.index("    def action_start(self)") : source.index("    def action_stop(self)")]
    assert "self._recon_active = True" in start
    assert "self._recon_active = False" in start, "a runner build failure does not restore Start"
