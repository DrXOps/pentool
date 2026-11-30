"""Scanner tab header: two cards on one row — target+settings | statistics.

The owner's final layout: the target and its settings share one framed card, the live numbers
get the second. The target field stays about three times shorter than the card.
"""

from __future__ import annotations

from pathlib import Path

import pytest

PRO_ROOT = Path(__file__).resolve().parents[3] / "pro"
SCANNER = PRO_ROOT / "pentool" / "tui" / "screens" / "scanner" / "screen.py"
SCANNER_CSS = PRO_ROOT / "pentool" / "tui" / "screens" / "scanner" / "screen.tcss"

pytestmark = pytest.mark.skipif(not SCANNER.is_file(), reason="PRO tree not checked out")


def test_two_cards_are_siblings_in_one_row() -> None:
    source = SCANNER.read_text(encoding="utf-8")

    assert "controls = Horizontal(" in source
    assert "                settings,\n                stats," in source
    assert "target_box" not in source, "третьей карточки быть не должно"
    assert "body.mount(controls)" in source
    assert "body.mount(stats)" not in source


def test_target_lives_in_the_settings_card() -> None:
    source = SCANNER.read_text(encoding="utf-8")
    settings_start = source.index("settings = Vertical(")
    controls_start = source.index("controls = Horizontal(")
    settings_body = source[settings_start:controls_start]

    assert 'id=f"target-input-{tab_id}"' in settings_body
    assert 'f"btn-checks-{tab_id}"' in settings_body


def test_the_css_keeps_the_target_input_short() -> None:
    css = SCANNER_CSS.read_text(encoding="utf-8")

    assert ".tab-controls-row {" in css and "layout: horizontal;" in css
    assert ".scan-target-area" not in css
    assert ".tab-target-input {" in css and "width: 24;" in css
    assert ".tab-stats-area {" in css and "width: 1fr;" in css, "карточки должны быть равной ширины"
