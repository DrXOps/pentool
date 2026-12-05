"""Recon surfaces stage errors instead of "done" with empty tables.

crt.sh failing (throttled / blocked network) produced no subdomains and no visible reason: the
run reported "Discovery complete: 0 subdomains…" with an empty log. The runner now puts the
stage error into `report.errors`, and the screen logs it and says when nothing was found.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "recon" / "screen.py"

pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")


def _screen():
    from pentool.tui.screens.recon.screen import ReconScreen

    screen = object.__new__(ReconScreen)
    logged: list[str] = []
    screen._recon_log = lambda msg, color="dim": logged.append(msg)  # type: ignore[method-assign]
    for name in ("_show_subdomains", "_show_endpoints", "_show_real_ips", "_show_fuzz"):
        setattr(screen, name, lambda report, **_kw: None)
    screen._update_dns_bypass_indicator = lambda: None  # type: ignore[method-assign]
    return screen, logged


def test_stage_errors_reach_the_recon_log() -> None:
    screen, logged = _screen()
    report = SimpleNamespace(
        errors=["crt.sh: TimeoutError"],
        subdomains=[],
        endpoints=[],
        param_fuzz=[],
        real_ips=[],
    )

    screen._display_results(report)

    assert any("crt.sh: TimeoutError" in line for line in logged), f"причина пустых таблиц не показана: {logged}"


def test_an_empty_run_says_that_nothing_was_found() -> None:
    screen, logged = _screen()
    report = SimpleNamespace(errors=[], subdomains=[], endpoints=[], param_fuzz=[], real_ips=[])

    screen._display_results(report)

    assert any("no results" in line for line in logged), (
        "пустой прогон должен говорить «ничего не найдено», а не молчать"
    )


def test_results_are_not_marked_as_empty() -> None:
    screen, logged = _screen()
    report = SimpleNamespace(
        errors=[],
        subdomains=[object()],
        endpoints=[],
        param_fuzz=[],
        real_ips=[],
    )

    screen._display_results(report)

    assert not any("no results" in line for line in logged)


def test_partial_results_are_painted_after_a_cancel() -> None:
    """Leaving the module cancels the run; what it already found must not be thrown away."""
    from types import SimpleNamespace as _NS

    screen, logged = _screen()
    partial = _NS(errors=[], subdomains=[object()], endpoints=[], param_fuzz=[], real_ips=[])
    screen._runner = _NS(last_report=partial)
    painted: list = []
    screen._display_results = lambda report, **_kw: painted.append(report)  # type: ignore[method-assign]

    screen._show_partial_results()

    assert painted == [partial]
    assert any("partial results" in line for line in logged)


def test_no_partial_paint_when_nothing_was_found() -> None:
    from types import SimpleNamespace as _NS

    screen, _logged = _screen()
    screen._runner = _NS(last_report=_NS(errors=[], subdomains=[], endpoints=[], param_fuzz=[], real_ips=[]))
    painted: list = []
    screen._display_results = lambda report, **_kw: painted.append(report)  # type: ignore[method-assign]

    screen._show_partial_results()

    assert painted == []
