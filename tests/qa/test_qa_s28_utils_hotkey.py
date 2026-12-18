"""QA regression (S28, hotkeys): the Utils sub-tab hotkeys must land on the tool.

Owner path: press `D` (Decoder), `C` (Comparer) or `Q` (Sequencer) from any
module. `module_catalog.UTILS_TABS` maps the three tools into the single Utils
module, and `PentoolApp.action_utils_tab` is expected to switch the module *and*
activate the sub-tab ("one keystroke still lands on the tool").

Real entry point: `pilot.press("D")` on the running `PentoolApp` (the binding in
`hotkeys/defaults.py` -> `action_utils_tab`). No mocking of the screen or the
tab strip; the assertion reads the active sub-tab of the real `TabbedContent`.

This test pins the behaviour the old `tests/e2e/test_navigation.py` asserted
against the pre-merge screen id (`screen-decoder`), which no longer exists — the
Utils module is `screen-utils` and the tool is a sub-tab inside it.
"""

from __future__ import annotations

import pytest

from pentool.core.config import Config, set_config
from pentool.tui.app import PentoolApp


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path):
    cfg = Config(
        db_path=str(tmp_path / "test.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19199,
        check_updates=False,
        recent_projects=[],
    )
    set_config(cfg)
    yield


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "expected_tab"),
    [("D", "utils-decoder"), ("C", "utils-comparer"), ("Q", "utils-sequencer")],
)
async def test_utils_hotkey_lands_on_its_subtab(key: str, expected_tab: str) -> None:
    from textual.widgets import TabbedContent

    from pentool.tui.screens.utils.screen import UtilsScreen

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press(key)
        for _ in range(40):
            await pilot.pause()

        screens = app.query(UtilsScreen)
        assert screens, f"Utils screen did not mount after pressing {key}"
        tabs = screens.first().query_one("#utils-tabs", TabbedContent)
        assert tabs.active == expected_tab, f"{key} landed on {tabs.active!r}, expected {expected_tab!r}"
        assert app._exception is None
