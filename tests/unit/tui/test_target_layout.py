"""Target: the Site Map card starts at the top, not half a screen down.

Owner: the Site Map card frame was shifted half a screen down. The cause was a config row
without a height rule (`1fr`) that ate half the screen. The row is gone: "Use AI" is a header
toggle in the buttons row now, and the site map starts directly under the module header.
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp


@pytest.mark.asyncio
async def test_site_map_starts_directly_under_the_header() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        for _ in range(12):
            await pilot.pause()
        app.action_switch_module("target")
        for _ in range(30):
            await pilot.pause()

        main_split = app.query_one("#main-split")
        screen = app.module_screen("target")
        assert not app.query("#tgt-config-row"), "отдельная строка настроек больше не нужна"
        assert main_split.region.y <= screen.region.y + 1, (
            f"the site map starts at row {main_split.region.y} while the screen starts at "
            f"{screen.region.y}: something pushed it down"
        )
