"""AI-gated controls go through one helper — no screen-local show/hide logic.

The owner asked for one standard after two complaints: a control that vanished with AI off
looked removed, and a control that stayed clickable with AI off looked broken. `apply_ai_gate`
is that standard; this guard keeps every AI-gated control on it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PRO = ROOT / "pro"

#: Files that gate AI-only controls. `apply_ai_gate` must be used; a local
#: `display = ai_on` (or a dialog variant chosen by AI mode) is the regression.
GATED_FILES = {
    "intruder screen": ROOT / "pentool/tui/screens/intruder/screen.py",
    "scanner screen": PRO / "pentool/tui/screens/scanner/screen.py",
    "checks dialog": PRO / "pentool/tui/dialogs/checks_dialog.py",
    "scanner exports": PRO / "pentool/tui/screens/scanner/screen.py",
    "target screen": ROOT / "pentool/tui/screens/target/screen.py",
}


@pytest.mark.parametrize(("name", "path"), sorted(GATED_FILES.items()))
def test_ai_gated_controls_use_the_shared_helper(name: str, path: Path) -> None:
    if not path.is_file():
        pytest.skip(f"{name}: not checked out (PRO tree absent)")
    source = path.read_text(encoding="utf-8")

    assert ("apply_ai_gate(" in source or "apply_gates(" in source), (
        f"{name}: AI/PRO контрол не использует общее правило"
    )
    assert "display = ai_on" not in source, f"{name}: контрол скрывается по AI — это регрессия"
    assert "display=ai_on" not in source, f"{name}: контрол скрывается по AI — это регрессия"


def test_the_checks_dialog_has_one_variant() -> None:
    """No second dialog chosen by AI mode: the controls are always present, gated."""
    dialog = GATED_FILES["checks dialog"]
    if not dialog.is_file():
        pytest.skip("PRO tree absent")
    source = dialog.read_text(encoding="utf-8")

    assert "if ai_on:" not in source, (
        "в диалоге снова появился вариант «при выключенном ИИ контролов нет» — "
        "должно быть одно окно с неактивными контролами"
    )
