"""The LLM assistant is gone from the main TUI: no AI tab, LED, glyph or controls."""

from __future__ import annotations

import asyncio
import types
from pathlib import Path
from unittest.mock import patch

from textual.app import App, ComposeResult

from pentool.core.config import Config, override_config
from pentool.tui.screens.dashboard.screen import DashboardScreen
from pentool.tui.screens.settings.screen import SETTINGS_PANE_IDS, SettingsScreen
from pentool.tui.screens.target.screen import TargetScreen
from pentool.tui.widgets.activity_indicator import ActivityIndicator


class _SettingsHost(App[None]):
    def compose(self) -> ComposeResult:
        yield SettingsScreen()


class _DashboardHost(App[None]):
    def __init__(self) -> None:
        super().__init__()
        self._cfg = types.SimpleNamespace(notifications_sound_enabled=False)

    def compose(self):
        self.mount(DashboardScreen())
        yield from []


def test_settings_has_no_ai_tab_or_controls(tmp_path, monkeypatch) -> None:
    async def _run() -> set[str]:
        async with _SettingsHost().run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            screen = pilot.app.query_one(SettingsScreen)
            ids = {node.id for node in pilot.app.query("*") if node.id}
            labels = [str(widget.render()) for widget in screen.query(".row-label")]
            assert not any("AI" in label for label in labels), f"AI labels remain: {labels!r}"
            return ids

    with override_config(Config.load(tmp_path / "config.yaml")):
        ids = asyncio.run(_run())
    assert "tab-ai" not in SETTINGS_PANE_IDS
    assert "tab-ai" not in ids
    assert "settings-save-ai" not in ids
    assert not any(widget_id.startswith("set-ai-") for widget_id in ids), f"AI controls remain: {sorted(ids)}"
    assert not hasattr(SettingsScreen, "_on_ai_switch_changed")
    assert not hasattr(SettingsScreen, "_save_ai_settings")


async def _dashboard_snapshot():
    async with _DashboardHost().run_test() as pilot:
        await pilot.pause()
        ids = {n.id for n in pilot.app.query("*") if n.id}
        texts = {}
        for n in pilot.app.query("*"):
            if n.id and n.id.startswith("led-"):
                texts[n.id] = str(getattr(n, "render", lambda: "")() or "")
        return ids, texts


def test_dashboard_has_no_ai_status_row_or_methods() -> None:
    with (
        patch.object(DashboardScreen, "_load_stats_bg", lambda self: None),
        patch.object(DashboardScreen, "_populate_projects", lambda self, *a, **k: None),
    ):
        ids, texts = asyncio.run(_dashboard_snapshot())
    assert {"led-proxy-bar", "led-scan-bar", "led-spider-bar", "led-threads-bar"} <= ids
    assert "led-ai-bar" not in ids
    assert "led-mcp-bar" not in ids
    assert "ai-status-panel" not in ids
    assert not any("AI:" in text or "MCP:" in text for text in texts.values())
    assert not hasattr(DashboardScreen, "update_ai_status")
    assert not hasattr(DashboardScreen, "update_mcp_status")
    assert not hasattr(DashboardScreen, "_update_ai_status")


def test_activity_indicator_has_no_ai_glyph_or_class() -> None:
    indicator = ActivityIndicator(app_ref=object())
    keys = [tracked.key for tracked in indicator._checkers]
    assert "ai" not in keys
    assert keys == ["proxy", "spider", "scanner", "intruder", "recon"]
    assert not hasattr(indicator, "_ai_cfg_on")
    css = (Path(__file__).resolve().parents[3] / "pentool" / "tui" / "widgets" / "activity_indicator.tcss").read_text(
        encoding="utf-8"
    )
    assert "ai-disabled" not in css


def test_target_has_no_ai_header_action_or_suggest_path() -> None:
    screen = object.__new__(TargetScreen)
    action_ids = [action.action for action in screen.header_spec().actions]
    assert "ai" not in action_ids
    assert {"add_scope", "crawl_scope", "export", "recon"} <= set(action_ids)
    assert not any("AI" in action.label for action in screen.header_spec().actions)
    assert not hasattr(TargetScreen, "_toggle_use_ai")
    assert not hasattr(TargetScreen, "_ai_suggest_endpoints")
    assert not hasattr(TargetScreen, "_sync_ai_ui")


def test_main_tui_has_no_llm_ai_wiring() -> None:
    root = Path(__file__).resolve().parents[3] / "pentool" / "tui"
    forbidden = ("ai_enabled", "ai_gate", "AiModeSyncMixin", "pentool.services.ai", "ai_mcp_")
    offenders: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for token in forbidden:
            if token in source:
                offenders.append((str(path.relative_to(root)), token))
    assert not offenders, f"LLM AI wiring still present in TUI: {offenders}"
