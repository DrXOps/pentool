"""UI opacity (Settings → Interface): CSS variables, the control, and its save path.

`Config.ui_opacity` (0.5–1.0) drives visibly dimmer theme surfaces: terminals drop
alpha, so `PentoolApp.get_css_variables` replaces `background` with an opaque
backdrop and blends `surface`/`panel`/`boost` toward it, and `apply_ui_opacity()`
re-runs the stylesheet after the user saves the new value.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from pentool.core.config import get_config
from pentool.tui.app import PentoolApp, _blend_hex
from pentool.tui.screens.settings.screen import SettingsScreen
from pentool.tui.widgets.option_cycler import OptionCycler
from pentool.tui.widgets.toolbar_button import ToolbarButton

BACKDROP_DARK = "#0a0a0a"


def _sum_rgb(hex_color: str) -> int:
    c = hex_color.lstrip("#")
    return int(c[0:2], 16) + int(c[2:4], 16) + int(c[4:6], 16)


def test_blend_hex_returns_opaque_mix() -> None:
    assert _blend_hex("#ffffff", "#000000", 0.5) == "#808080"
    assert _blend_hex("#ffffff", "#000000", 1.0) == "#ffffff"
    assert _blend_hex("#ffffff", "#000000", 0.0) == "#000000"
    # Unparseable input is passed through untouched.
    assert _blend_hex("#zzzzzz", "#000000", 0.5) == "#zzzzzz"


def test_lower_opacity_moves_surface_farther_from_opaque() -> None:
    opaque = "#262626"
    backdrop = BACKDROP_DARK

    def distance(hex_color: str) -> int:
        c = hex_color.lstrip("#")
        o = opaque.lstrip("#")
        return sum(abs(int(c[i : i + 2], 16) - int(o[i : i + 2], 16)) for i in (0, 2, 4))

    d90 = distance(_blend_hex(opaque, backdrop, 0.9))
    d50 = distance(_blend_hex(opaque, backdrop, 0.5))
    assert d50 > d90


@pytest.mark.e2e
class TestUiOpacity:
    async def test_variables_are_blended_below_one(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cfg = get_config()
        monkeypatch.setattr(cfg, "ui_opacity", 1.0)
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            opaque = app.get_css_variables()

            monkeypatch.setattr(cfg, "ui_opacity", 0.85)
            variables = app.get_css_variables()
            if _sum_rgb(opaque["background"]) < 300:
                assert variables["background"] == BACKDROP_DARK, variables["background"]
            else:
                assert variables["background"] == "#f5f5f5", variables["background"]
            for key in ("surface", "panel", "boost"):
                assert variables[key] != opaque[key], f"{key} must visibly change at 0.85"
                assert variables[key].startswith("#") and len(variables[key]) == 7
            app.apply_ui_opacity()  # must not raise
            await pilot.pause()
            assert app._exception is None

    async def test_variables_stay_raw_at_full_opacity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cfg = get_config()
        monkeypatch.setattr(cfg, "ui_opacity", 1.0)
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            variables = app.get_css_variables()
            raw = super(PentoolApp, app).get_css_variables()
            for key in ("background", "surface", "panel", "boost"):
                assert variables[key] == raw[key], f"{key} must stay untouched at 1.0"

    async def test_a_config_update_redraws_the_stylesheet(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Saving a new opacity reaches the live app through ConfigChanged, not only disk."""
        cfg = get_config()
        monkeypatch.setattr(cfg, "ui_opacity", 0.85)
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            at_85 = dict(app.stylesheet._variables)
            assert not at_85["surface"].startswith("rgba("), at_85["surface"]

            cfg.update(ui_opacity=0.6)
            await pilot.pause()
            await pilot.pause()

            at_60 = app.stylesheet._variables
            assert at_60["surface"] != at_85["surface"], "lower opacity must redraw surfaces"
            assert at_60["panel"] != at_85["panel"]
            assert at_60["background"] == at_85["background"]

    async def test_the_shell_actually_paints_the_blended_surface(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The window frame must paint `$surface`, not be transparent.

        Regression guard: the blend in `get_css_variables` was already right, but
        with `#app-shell { background: transparent }` no blended pixel ever reached
        the terminal, so the setting did nothing by eye (probe:
        `test_probe_opacity_visible.py`).
        """
        from textual.color import Color

        cfg = get_config()
        monkeypatch.setattr(cfg, "ui_opacity", 0.5)
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()

            shell_bg = app.query_one("#app-shell").styles.background
            assert shell_bg is not None and getattr(shell_bg, "a", 0) != 0, (
                f"#app-shell must paint a background, got {shell_bg!r}"
            )
            variables = app.get_css_variables()
            assert shell_bg == Color.parse(
                variables["surface"]
            ), "the shell must paint the blended surface variable"
            assert shell_bg != Color.parse(
                super(PentoolApp, app).get_css_variables()["surface"]
            ), "at 0.5 the shell must not paint the raw, unblended surface"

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
