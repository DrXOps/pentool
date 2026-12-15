"""Recon log: a run says what it is doing, not just "discovering".

Owner report (2026-12-15): "the recon log needs a bit more information", and
"if Settings limit requests per host, write it to the log - same for Scanner".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pentool.utils import rate_limit

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "recon" / "screen.py"
pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")

if PRO_SCREEN.is_file():
    from pentool.tui.screens.recon.screen import ReconScreen


@pytest.fixture(autouse=True)
def _clean_limit():
    rate_limit.reset()
    yield
    rate_limit.reset()


def _screen(logged: list[str]):
    screen = object.__new__(ReconScreen)
    screen._run_phases = None
    screen._recon_log = lambda msg, color="dim": logged.append(str(msg))  # type: ignore[method-assign]
    return screen


def test_the_run_header_lists_stages_and_the_host_limit() -> None:
    rate_limit.set_rate_limit(3.0)
    logged: list[str] = []
    screen = _screen(logged)

    screen._log_run_header("example.com")

    text = " ".join(logged)
    assert "example.com" in text
    assert "subdomains" in text and "endpoints" in text, "the stages of this run must be named"
    assert "3 req/s" in text, "the active per-host limit must appear in the run log"
    assert "concurrency" in text


def test_the_run_header_says_unlimited_when_no_limit_is_set() -> None:
    rate_limit.reset()
    logged: list[str] = []
    screen = _screen(logged)

    screen._log_run_header("example.com")

    assert "unlimited" in " ".join(logged)
