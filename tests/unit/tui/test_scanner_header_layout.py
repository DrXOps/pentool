"""Scanner tab header: three cards on one row — Target | Settings | Statistics.

The owner asked for the block with the target and settings to sit *beside* the statistics, and
for the target input to be about three times shorter. The target has its own narrow card now; the
settings and the numbers are the other two.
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


def test_the_three_cards_are_siblings_in_one_row() -> None:
    source = _source()

    assert "target_box = Vertical(" in source, "у таргета должна быть своя карточка"
    assert "controls = Horizontal(" in source
    assert "target_box,\n                settings,\n                stats," in source
    assert "body.mount(controls)" in source
    assert "body.mount(stats)" not in source, "статистика больше не монтируется отдельной строкой"


def test_the_target_is_not_inside_the_settings_card() -> None:
    source = _source()
    settings_start = source.index("settings = Vertical(")
    controls_start = source.index("controls = Horizontal(")
    settings_body = source[settings_start:controls_start]

    assert 'id=f"target-input-{tab_id}"' not in settings_body, (
        "поле таргета осталось в карточке настроек — оно должно быть в своей карточке"
    )


def test_the_resize_handle_splits_the_controls_row_from_the_results() -> None:
    source = _source()

    assert 'f"controls-row-{tab_id}"' in source
    assert 'f"results-area-{tab_id}"' in source


def test_the_css_keeps_the_target_card_and_input_narrow() -> None:
    css = SCANNER_CSS.read_text(encoding="utf-8")

    assert ".tab-controls-row {" in css and "layout: horizontal;" in css
    assert ".scan-target-area {" in css and "width: 34;" in css
    assert ".tab-target-input {" in css and "width: 24;" in css, "инпут таргета должен быть коротким"
    assert ".tab-stats-area {" in css and "width: 28;" in css
