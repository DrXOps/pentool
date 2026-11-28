"""A module header action must name a method that exists (Scanner pause crashed the TUI).

The Scanner header called `self.action_toggle_pause_scan()` — the method is `action_toggle_pause`,
so pressing Pause raised `AttributeError` inside Textual's message handler and the app treated it
as fatal:

    FATAL EXCEPTION: 'ScannerScreen' object has no attribute 'action_toggle_pause_scan'

The guard is static (AST over the PRO screen): every `self.<method>()` referenced from
`header_action` must be defined on the screen class.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PRO_ROOT = Path(__file__).resolve().parents[3] / "pro"
SCANNER = PRO_ROOT / "pentool" / "tui" / "screens" / "scanner" / "screen.py"

pytestmark = pytest.mark.skipif(not SCANNER.is_file(), reason="PRO tree not checked out")


def _methods_called_from_header_action(source: str) -> set[str]:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "header_action":
            called: set[str] = set()
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and isinstance(sub.func.value, ast.Name)
                    and sub.func.value.id == "self"
                ):
                    called.add(sub.func.attr)
            return called
    raise AssertionError("ScannerScreen.header_action not found")


def test_scanner_header_actions_exist_on_the_screen() -> None:
    from pentool.tui.screens.scanner.screen import ScannerScreen

    called = _methods_called_from_header_action(SCANNER.read_text(encoding="utf-8"))
    missing = sorted(name for name in called if name.startswith("action_") and not hasattr(ScannerScreen, name))
    assert not missing, (
        "кнопка шапки зовёт несуществующий метод — это AttributeError внутри обработчика Textual "
        f"(фатально для TUI): {', '.join(missing)}"
    )
