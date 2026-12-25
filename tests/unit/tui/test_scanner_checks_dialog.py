"""ChecksDialog has no AI controls after the LLM layer cut."""

from __future__ import annotations

import sys

import pytest
from textual.app import App
from textual.widgets import Static

pro_available = False
try:
    sys.path.insert(0, "pro")
    from pentool.tui.dialogs.checks_dialog import ChecksDialog

    pro_available = True
except Exception:
    pro_available = False


pytestmark = pytest.mark.skipif(not pro_available, reason="pro/ submodule not available")


def _make_dialog():
    return ChecksDialog(
        get_values=lambda: {},
        set_value=lambda k, v: None,
    )


class _Host(App[None]):
    def __init__(self, dialog):
        super().__init__()
        self._dialog = dialog

    def compose(self):
        yield Static("host")
        yield self._dialog


async def _mounted_ids():
    dlg = _make_dialog()
    app = _Host(dlg)
    async with app.run_test() as pilot:
        await pilot.pause()
        return {node.id for node in app.query("*") if node.id}


@pytest.mark.asyncio
async def test_ai_controls_are_gone():
    ids = await _mounted_ids()
    assert "btn-ai-select" not in ids
    assert "chk-ai-bypass" not in ids
    assert "btn-select-all" in ids
    assert "btn-apply" in ids
    assert "btn-close" in ids
