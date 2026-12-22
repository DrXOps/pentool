"""`NotifyMixin` is the single way to notify, and the direct calls may only shrink."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

from pentool.tui.mixins.notify import NotifyMixin
from pentool.tui.screens.module_screen import ModuleScreen

ROOT = Path(__file__).resolve().parents[3]
SCREENS = ROOT / "pentool/tui/screens"

#: Call sites that still reach for `self.app.notify(...)` directly. Migrate screens one by one;
#: this number may only go down.
DIRECT_NOTIFY_BUDGET = 77


def _direct_calls() -> int:
    """Count ``self.app.notify(`` occurrences under ``pentool/tui/screens`` in pure Python."""
    pattern = re.compile(r"self\.app\.notify\(")
    return sum(
        len(pattern.findall(path.read_text(encoding="utf-8", errors="replace")))
        for path in SCREENS.rglob("*.py")
    )


def test_module_screen_exposes_the_mixin() -> None:
    assert issubclass(ModuleScreen, NotifyMixin), "ModuleScreen должен наследовать NotifyMixin"
    assert hasattr(ModuleScreen, "notify_user"), "нет единого метода уведомления"


def test_notify_never_raises_without_an_app() -> None:
    class _Bare(NotifyMixin):
        pass

    bare = _Bare()
    with patch("pentool.tui.mixins.notify.logger") as mock_logger:
        bare.notify_user("сообщение")

    # No app attached: the toast is dropped and the drop is logged (never raised).
    mock_logger.debug.assert_called_once()
    log_args = mock_logger.debug.call_args.args
    assert "no app attached" in log_args[0], "the dropped notification must be logged"
    assert log_args[2] == "сообщение", "the dropped message is recorded in the log call"


def test_direct_app_notify_calls_do_not_grow() -> None:
    calls = _direct_calls()
    assert calls <= DIRECT_NOTIFY_BUDGET, (
        f"прямых self.app.notify(...) стало больше: {calls} (было {DIRECT_NOTIFY_BUDGET}); используйте notify_user()"
    )
