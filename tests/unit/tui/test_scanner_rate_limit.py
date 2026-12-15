"""Scanner: the max requests/second (rate cap) control.

The owner asked for a way to cap how many requests per second the scanner sends.
These tests pin the field in the start controls, the value reaching the scan
configuration, and the rows staying inside the action box (the old layout only
had room for four fields — a fifth was clipped).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Input

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "scanner" / "screen.py"

pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")

if PRO_SCREEN.is_file():
    from pentool.tui.screens.scanner.screen import ScannerScreen


class _App(App):
    def compose(self) -> ComposeResult:
        yield ScannerScreen()


async def _mounted(pilot) -> ScannerScreen:  # noqa: ANN001
    for _ in range(40):
        await pilot.pause()
    return pilot.app.query_one(ScannerScreen)


def test_the_scan_log_names_the_active_per_host_limit() -> None:
    """Owner request: if Settings limits requests per host, the Scanner log says so."""
    from pentool.utils import rate_limit

    rate_limit.reset()
    try:
        screen = object.__new__(ScannerScreen)
        assert "unlimited" in screen._host_limit_text()

        rate_limit.set_rate_limit(2.0)
        text = screen._host_limit_text()
        assert "2 req/s" in text, text
    finally:
        rate_limit.reset()


async def test_the_rate_cap_field_sits_in_the_request_rate_row() -> None:
    app = _App()
    async with app.run_test(size=(170, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        field = screen.query_one(f"#opt-maxrps-{tab_id}", Input)
        assert field.value == "0", "0 means unlimited — the documented default"

        rate_row = screen.query_one(f"#scan-rate-row-{tab_id}")
        ids = [child.id for child in rate_row.children]
        assert f"opt-threads-{tab_id}" in ids
        assert f"opt-delay-{tab_id}" in ids
        assert f"opt-maxrps-{tab_id}" in ids
        assert ids.index(f"opt-maxrps-{tab_id}") > ids.index(f"opt-delay-{tab_id}")


async def test_the_rate_cap_field_is_fully_visible() -> None:
    """A clipped field would be unusable: inputs need a real region inside the box."""
    app = _App()
    async with app.run_test(size=(170, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        field = screen.query_one(f"#opt-maxrps-{tab_id}", Input)
        box = screen.query_one(f"#scan-actions-{tab_id}")
        assert field.region.width >= 6 and field.region.height >= 1
        assert box.region.contains_region(field.region), (
            f"the rate cap input {field.region} is outside the actions box {box.region}"
        )
        # Every option row must fit: the old single row with four fields had no
        # space for a fifth and the extra row pushed the button row out.
        for row_id in ("scan-rate-row", "scan-crawl-row", "scan-actions-row1", "scan-actions-row2"):
            row = screen.query_one(f"#{row_id}-{tab_id}")
            assert row.region.height >= 1 and box.region.contains_region(row.region), f"{row_id} is clipped"


async def test_start_scan_passes_the_rate_cap_to_the_scan(monkeypatch) -> None:  # noqa: ANN001
    app = _App()
    async with app.run_test(size=(170, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        screen.query_one(f"#target-input-{tab_id}", Input).value = "https://example.com"
        screen.query_one(f"#opt-maxrps-{tab_id}", Input).value = "12.5"

        api = MagicMock()
        api.save_tab = AsyncMock()
        monkeypatch.setattr(screen, "_get_or_create_api_for", lambda state, db_path: api)

        captured: dict = {}

        def fake_run(
            targets,
            check_names=None,
            threads=5,
            delay_sec=0.0,
            max_depth=3,
            max_pages=100,
            resume=False,
            js_crawl=False,
            use_ai=False,
            skip_crawl=False,
            max_rps=0.0,
        ):
            captured.update(
                {
                    "targets": targets,
                    "threads": threads,
                    "delay_sec": delay_sec,
                    "max_rps": max_rps,
                }
            )

        monkeypatch.setattr(screen, "_run_active_scan", fake_run)

        screen.action_start_scan()
        await pilot.pause()

        assert captured, "action_start_scan did not start a scan"
        assert captured["max_rps"] == 12.5
        assert screen._last_max_rps == 12.5, "the cap must survive for Resume"


async def test_resume_rereads_the_rate_cap_from_the_ui(monkeypatch) -> None:  # noqa: ANN001
    app = _App()
    async with app.run_test(size=(170, 45)) as pilot:
        screen = await _mounted(pilot)
        tab_id = screen._active_tab_id
        screen.query_one(f"#opt-maxrps-{tab_id}", Input).value = "3"
        screen._last_targets = ["https://example.com"]
        screen._paused = True
        screen._scanning = False

        captured: dict = {}

        def fake_run(*args, **kwargs):
            captured.update(kwargs)
            captured["args"] = args

        monkeypatch.setattr(screen, "_run_active_scan", fake_run)

        screen.action_resume_scan()
        await pilot.pause()

        assert captured.get("max_rps") == 3.0
