"""Dashboard AI status: one AI row in the STATUS block, no separate AI panel.

The ML layer UI shows a single ``AI:`` status row (``led-ai-bar``) instead of
the former model-server row plus a separate AI row.
"""

from __future__ import annotations

import types
from unittest.mock import patch

from textual.app import App

from pentool.tui.screens.dashboard.screen import DashboardScreen


class _Host(App[None]):
    def __init__(self):
        super().__init__()
        self._cfg = types.SimpleNamespace(ai_enabled=True, notifications_sound_enabled=False)

    def compose(self):
        self.mount(DashboardScreen())
        yield from []


async def _ids_with(app):
    async with app.run_test() as pilot:
        await pilot.pause()
        ids = {n.id for n in app.query("*") if n.id}
        texts = {}
        for n in app.query("*"):
            if n.id and n.id.startswith("led-"):
                texts[n.id] = getattr(n, "render", lambda: "")() or ""
                try:
                    texts[n.id] = n._content or ""
                except Exception:
                    pass
        return ids, texts


def test_status_block_has_one_ai_row_and_no_ai_panel():
    import asyncio

    app = _Host()
    # heavy dashboard startup hooks are background/no-op-safe here
    with (
        patch.object(DashboardScreen, "_load_stats_bg", lambda self: None),
        patch.object(DashboardScreen, "_populate_projects", lambda self, *a, **k: None),
    ):
        ids, texts = asyncio.run(_ids_with(app))
    assert "led-ai-bar" in ids, "expected the AI status row in the STATUS block"
    assert not any(row_id.startswith("led-mcp-") for row_id in ids), (
        "the old model-server row must be merged into the AI row"
    )
    assert "ai-status-panel" not in ids, "standalone AI STATUS block should be gone"
    ai_row_text = str(texts.get("led-ai-bar", ""))
    assert "AI:" in ai_row_text
    assert "MCP" not in ai_row_text


def test_ai_status_row_states_use_ai_label_only():
    calls: list[tuple[str, str, str]] = []
    screen = object.__new__(DashboardScreen)
    screen._set_led_bar = lambda bar_id, color, text: calls.append((bar_id, color, text))  # type: ignore[method-assign]

    screen.update_ai_status(running=True)
    screen.update_ai_status(running=False, ready=True)
    screen.update_ai_status(running=False, ready=False)

    assert [call[0] for call in calls] == ["led-ai-bar", "led-ai-bar", "led-ai-bar"]
    assert [call[2] for call in calls] == [
        "AI: [bold green]RUNNING[/bold green]",
        "AI: [cyan]READY[/cyan]",
        "AI: [dim]OFF[/dim]",
    ]
    assert all("MCP" not in call[2] for call in calls)
