"""Scanner tab header: one block on the left, two on the right.

The owner's layout: the target and its settings share one framed card (left), and the right
column holds the per-tab action box (Start/Stop/Export/Clear/Repeater/…) above the live
numbers card. The target field stays about three times shorter than the card.
"""

from __future__ import annotations

from pathlib import Path

import pytest

PRO_ROOT = Path(__file__).resolve().parents[3] / "pro"
SCANNER = PRO_ROOT / "pentool" / "tui" / "screens" / "scanner" / "screen.py"
SCANNER_CSS = PRO_ROOT / "pentool" / "tui" / "screens" / "scanner" / "screen.tcss"

pytestmark = pytest.mark.skipif(not SCANNER.is_file(), reason="PRO tree not checked out")


def test_the_row_is_settings_on_the_left_and_two_blocks_on_the_right() -> None:
    source = SCANNER.read_text(encoding="utf-8")

    assert "controls = Horizontal(" in source
    assert "                settings,\n                right_column," in source
    assert "right_column = Vertical(\n                actions_box,\n                stats," in source
    assert "target_box" not in source, "третьей карточки быть не должно"
    assert "body.mount(controls)" in source
    assert "body.mount(stats)" not in source


def test_the_action_box_sits_above_the_stats_card() -> None:
    """Owner: per-tab buttons in their own framed box over the statistics."""
    source = SCANNER.read_text(encoding="utf-8")

    assert 'classes="card scan-actions"' in source, "the action box must be framed"
    assert 'id=f"scan-actions-{tab_id}"' in source
    for verb in ("start", "stop", "repeater", "export", "clear", "passive", "fp"):
        assert f'self._scan_button("{verb}"' in source, f"button {verb} is not in the tab box"
    # The tab pair is a module action (like Repeater's) — outside the tab.
    for verb in ("new_tab", "close_tab"):
        assert f'self._scan_button("{verb}"' not in source, f"{verb} must not be a tab button"
    header = source[source.index("def header_spec") : source.index("def header_action")]
    assert '"new_tab"' in header and '"close_tab"' in header, "the tab pair is missing from the strip"
    # Threads/Delay/Depth/Pages are the density of the run: they sit with Start/Stop.
    box = source[source.index("actions_box = Vertical(") : source.index("right_column = Vertical(")]
    assert "options_row" in box, "options are not in the action box"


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
    assert ".scan-actions {" in css and ".scan-actions-row {" in css, "бокс действий не описан в CSS"
