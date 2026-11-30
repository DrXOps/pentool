"""Scanner tab header: controls and statistics on one row (owner's request).

The statistics block was mounted *below* the target/settings card, which cost a whole band of
the terminal. They are now siblings in a horizontal `tab-controls-row`, with the resize handle
between that row and the results.
"""

from __future__ import annotations

from pathlib import Path

import pytest

PRO_ROOT = Path(__file__).resolve().parents[3] / "pro"
SCANNER = PRO_ROOT / "pentool" / "tui" / "screens" / "scanner" / "screen.py"
SCANNER_CSS = PRO_ROOT / "pentool" / "tui" / "screens" / "scanner" / "screen.tcss"

pytestmark = pytest.mark.skipif(not SCANNER.is_file(), reason="PRO tree not checked out")


def _source() -> str:
    return SCANNER.read_text(encoding="utf-8")


def test_controls_and_stats_are_siblings_in_one_row() -> None:
    source = _source()

    assert "controls = Horizontal(" in source
    assert "settings,\n                stats," in source, "карточки должны быть в одном Horizontal"
    assert "body.mount(controls)" in source
    assert "body.mount(stats)" not in source, "статистика больше не монтируется отдельной строкой"


def test_the_resize_handle_splits_the_controls_row_from_the_results() -> None:
    source = _source()

    assert 'f"controls-row-{tab_id}"' in source
    assert 'f"results-area-{tab_id}"' in source


def test_the_row_is_horizontal_and_the_stats_card_is_narrow() -> None:
    css = SCANNER_CSS.read_text(encoding="utf-8")

    assert ".tab-controls-row {" in css
    assert "layout: horizontal;" in css
    assert ".tab-stats-area {" in css and "width: 28;" in css
