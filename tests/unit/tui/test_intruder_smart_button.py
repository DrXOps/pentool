"""Intruder: the Smart payload button carries the brain icon (bugs-tui BUG-42).

The button read as a plain "Smart" next to "Generate", while the dialog it opens
is titled "🧠 Smart Payload Generator (PRO)" and the result toast starts with
the same icon. These tests pin the label and its tooltip in both AI modes.
"""

from __future__ import annotations

import pytest
from textual.app import App, ComposeResult

from pentool.tui.screens.intruder.screen import IntruderScreen


class _App(App):
    def compose(self) -> ComposeResult:
        yield IntruderScreen()


async def _mounted(pilot) -> tuple[IntruderScreen, str]:  # noqa: ANN001
    screen = pilot.app.query_one(IntruderScreen)
    tid = screen._tc_panel.active_tab_id
    for _ in range(120):
        if screen.query(f"#results-table-{tid}"):
            break
        await pilot.pause()
    for _ in range(5):
        await pilot.pause()
    return screen, tid


@pytest.mark.asyncio
async def test_the_smart_button_shows_the_brain_icon() -> None:
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen, tid = await _mounted(pilot)

        button = screen.query_one(f"#btn-payload-smart-{tid}")
        assert "🧠" in button.label, f"the Smart button lost the brain icon: {button.label!r}"
        assert "Smart" in button.label


@pytest.mark.asyncio
async def test_the_brain_button_fits_the_payloads_toolbar() -> None:
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen, tid = await _mounted(pilot)

        toolbar = screen.query_one(f"#payload-buttons-toolbar-{tid}")
        button = screen.query_one(f"#btn-payload-smart-{tid}")
        assert button.region.x + button.region.width <= toolbar.region.x + toolbar.region.width, (
            "the Smart button is clipped at the right edge of the payloads toolbar"
        )


@pytest.mark.asyncio
async def test_the_brain_label_survives_the_gates(monkeypatch) -> None:  # noqa: ANN001
    """AI/pro gating changes the tooltip, never the label."""
    from pentool.core.license import LicenseInfo

    monkeypatch.setattr(
        "pentool.core.license.get_session_license",
        lambda: LicenseInfo(valid=True, plan="pro", features=["payloads_pro"]),
    )
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen, tid = await _mounted(pilot)
        button = screen.query_one(f"#btn-payload-smart-{tid}")

        screen._sync_ai_ui_for_tab(tid, False)
        await pilot.pause()
        assert "🧠" in button.label
        assert "Settings" in button.tooltip

        screen._sync_ai_ui_for_tab(tid, True)
        await pilot.pause()
        assert "🧠" in button.label
        assert "🧠" in button.tooltip, "the enabled tooltip should name the Smart generator"
