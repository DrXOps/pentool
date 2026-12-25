"""Intruder Smart payloads: deterministic PRO feature, no AI gate.

The Smart payloads button stays visible on every tab and is enabled iff the session
licence carries ``payloads_pro``. It never consults AI mode and opens the dialog that
calls ``payloads_pro.generate_smart_payloads``.
"""

from __future__ import annotations

import types

import pytest
from textual.app import App, ComposeResult

from pentool.core.license import LicenseInfo
from pentool.tui.dialogs.intruder_smart_payloads import SmartPayloadsDialog
from pentool.tui.pro_gate import PRO_REQUIRED_TOOLTIP
from pentool.tui.screens.intruder.screen import IntruderScreen

PRO_LICENSE = LicenseInfo(valid=True, plan="pro", features=["payloads_pro"])
FREE_LICENSE = LicenseInfo(valid=True, plan="free", features=[])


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


def _no_ai_config(monkeypatch) -> None:  # noqa: ANN001
    """Config proxy that fails loudly if the screen tries to read ``ai_enabled``."""
    import pentool.core.config as cfg_mod

    real = cfg_mod.get_config()

    class _NoAiConfig:
        def __getattr__(self, name):
            if name == "ai_enabled":
                raise AssertionError("Smart payloads must not depend on AI mode")
            return getattr(real, name)

    monkeypatch.setattr(cfg_mod, "get_config", lambda: _NoAiConfig())


@pytest.mark.asyncio
async def test_smart_button_label_is_pro_without_ai_icon(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: PRO_LICENSE)
    _no_ai_config(monkeypatch)
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen, tid = await _mounted(pilot)
        button = screen.query_one(f"#btn-payload-smart-{tid}")
        assert button.label == "Smart payloads (PRO)"
        assert "🧠" not in button.label
        assert "AI" not in button.label
        assert button.disabled is False
        assert button.tooltip == "Generate context-aware payloads (PRO)"


@pytest.mark.asyncio
async def test_smart_button_fits_the_payloads_toolbar(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: PRO_LICENSE)
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen, tid = await _mounted(pilot)
        toolbar = screen.query_one(f"#payload-buttons-toolbar-{tid}")
        button = screen.query_one(f"#btn-payload-smart-{tid}")
        assert button.region.x + button.region.width <= toolbar.region.x + toolbar.region.width, (
            "the Smart payloads button is clipped at the right edge of the payloads toolbar"
        )


@pytest.mark.asyncio
async def test_smart_button_disabled_without_payloads_pro(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: FREE_LICENSE)
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen, tid = await _mounted(pilot)
        button = screen.query_one(f"#btn-payload-smart-{tid}")
        assert button.display is True
        assert button.disabled is True
        assert button.tooltip == PRO_REQUIRED_TOOLTIP

        messages: list[tuple] = []
        screen.notify_user = lambda *a, **k: messages.append((a, k))  # type: ignore[method-assign]
        screen._open_smart_payloads_dialog()
        assert messages and "PRO license" in messages[0][0][0]


async def _wait_for_dialog(app, pilot) -> SmartPayloadsDialog:  # noqa: ANN001
    for _ in range(100):
        await pilot.pause()
        if isinstance(app.screen, SmartPayloadsDialog):
            return app.screen
    raise AssertionError(f"SmartPayloadsDialog did not open; active screen is {app.screen!r}")


@pytest.mark.asyncio
async def test_smart_button_opens_dialog_without_ai_enabled(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: PRO_LICENSE)
    _no_ai_config(monkeypatch)
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen, _tid = await _mounted(pilot)
        screen._open_smart_payloads_dialog()
        assert isinstance(await _wait_for_dialog(app, pilot), SmartPayloadsDialog)


@pytest.mark.asyncio
async def test_smart_dialog_uses_deterministic_payloads_pro_plugin(monkeypatch) -> None:  # noqa: ANN001
    calls: list[dict] = []

    class _FakePayloadsPro:
        def generate_smart_payloads(self, **kwargs):
            calls.append(kwargs)
            return ["' OR 1=1--", "<script>alert(1)</script>"]

    monkeypatch.setattr("pentool.core.plugin_manager.load_pro_module", lambda name: _FakePayloadsPro())
    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: PRO_LICENSE)
    _no_ai_config(monkeypatch)
    app = _App()
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        screen, _tid = await _mounted(pilot)
        screen._open_smart_payloads_dialog()
        dialog = await _wait_for_dialog(app, pilot)
        dialog._generate()
        await pilot.pause()
        assert calls and calls[0]["context"] == "string"
        assert calls[0]["count"] == 50


def test_smart_sync_walks_tabs_by_id() -> None:
    screen = object.__new__(IntruderScreen)
    screen._tabs = [types.SimpleNamespace(tab_id="t-1"), types.SimpleNamespace(tab_id="t-2")]
    seen: list[str] = []
    screen._sync_smart_gate_for_tab = seen.append  # type: ignore[method-assign]
    screen._sync_smart_gates()
    assert seen == ["t-1", "t-2"]
