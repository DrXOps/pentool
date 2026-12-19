"""UI opacity (Settings → Interface): CSS variables, the control, and its save path.

`Config.ui_opacity` (0.5–1.0) drives translucent theme surfaces: `PentoolApp.get_css_variables`
turns `background`/`surface`/`panel`/`boost` into `rgba(...)` while opacity < 1, and
`apply_ui_opacity()` re-runs the stylesheet after the user saves the new value.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from pentool.core.config import get_config
from pentool.tui.app import PentoolApp, _with_alpha
from pentool.tui.screens.settings.screen import SettingsScreen
from pentool.tui.widgets.option_cycler import OptionCycler
from pentool.tui.widgets.toolbar_button import ToolbarButton


def test_with_alpha_converts_hex_and_keeps_others() -> None:
    assert _with_alpha("#121212", 0.85) == "rgba(18,18,18,0.85)"
    assert _with_alpha(" #1E1E1E ", 0.5) == "rgba(30,30,30,0.50)"
    # Already-alpha / unparseable values are passed through untouched.
    assert _with_alpha("#FFFFFF0A", 0.85) == "#FFFFFF0A"
    assert _with_alpha("#zzzzzz", 0.85) == "#zzzzzz"


@pytest.mark.e2e
class TestUiOpacity:
    async def test_variables_are_translucent_below_one(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cfg = get_config()
        monkeypatch.setattr(cfg, "ui_opacity", 0.85)
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            variables = app.get_css_variables()
            assert variables["background"].startswith("rgba("), variables["background"]
            assert variables["surface"].startswith("rgba("), variables["surface"]
            assert variables["panel"].startswith("rgba("), variables["panel"]
            app.apply_ui_opacity()  # must not raise
            await pilot.pause()
            assert app._exception is None

    async def test_variables_stay_hex_at_full_opacity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cfg = get_config()
        monkeypatch.setattr(cfg, "ui_opacity", 1.0)
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            assert app.get_css_variables()["background"].startswith("#")

    async def test_a_config_update_redraws_the_stylesheet(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Saving a new opacity reaches the live app through ConfigChanged, not only disk."""
        cfg = get_config()
        monkeypatch.setattr(cfg, "ui_opacity", 0.85)
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            assert app.stylesheet._variables["background"].startswith("rgba(")

            cfg.update(ui_opacity=0.6)
            await pilot.pause()
            await pilot.pause()

            assert app.stylesheet._variables["background"] == "rgba(18,18,18,0.60)"

    async def test_settings_control_exists_prefills_and_saves(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cfg = get_config()
        monkeypatch.setattr(cfg, "ui_opacity", 0.7)
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            settings = await app.ensure_module_screen("settings", SettingsScreen)
            assert settings is not None
            await pilot.pause()
            cycler = settings.query_one("#set-ui-opacity", OptionCycler)
            assert cycler.value == "0.70", "the saved opacity must prefill the control"

            cycler.set_value("0.55")
            captured: dict[str, object] = {}

            def _capture(_self, changes, message):
                captured.update(changes)

            with patch.object(SettingsScreen, "_save_settings", _capture):
                button = settings.query_one("#settings-save", ToolbarButton)
                button.post_message(ToolbarButton.Pressed(button))
                await pilot.pause()
                await pilot.pause()

            assert captured.get("ui_opacity") == pytest.approx(0.55)
