"""Probe: is the ui_opacity blend actually painted, or only in CSS variables?

Boots PentoolApp at 140x40 with ui_opacity 0.5 and 1.0, counts the real
BACKGROUND colours in the composited output (what the eye sees), and fails
when the blended colours never reach a single cell.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from pentool.core.config import get_config
from pentool.tui.app import PentoolApp, _blend_hex


def _painted_bg_counts(app: PentoolApp) -> Counter[str]:
    """Count composited cells per background colour (compositor output)."""
    counts: Counter[str] = Counter()
    strips = app.screen._compositor.render_strips(app.screen.size)
    for strip in strips:
        for segment in strip:
            style = segment.style
            bg = style.bgcolor if style is not None else None
            name = getattr(bg, "name", None) or "default"
            counts[str(name)] += len(segment.text)
    return counts


def _transparent_widgets(app: PentoolApp) -> list[str]:
    """Widgets whose own background paints nothing (alpha 0)."""
    found: list[str] = []
    for widget in app.query("*"):
        try:
            bg = widget.styles.background
        except Exception:
            continue
        if bg is None or getattr(bg, "a", 1) == 0:
            found.append(f"{type(widget).__name__}#{widget.id or ''}")
    return found


async def _snapshot(
    monkeypatch: pytest.MonkeyPatch, opacity: float
) -> tuple[Counter[str], dict[str, str], str, list[str], list[Any]]:
    cfg = get_config()
    monkeypatch.setattr(cfg, "ui_opacity", opacity)
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await pilot.pause()
        counts = _painted_bg_counts(app)
        variables = app.get_css_variables()
        screen_bg = str(app.screen.styles.background)
        empty = _transparent_widgets(app)
        top = counts.most_common(5)
        return counts, variables, screen_bg, empty, top


@pytest.mark.e2e
class TestOpacityProbe:
    async def test_blended_background_is_painted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        c10, v10, s10, empty10, top10 = await _snapshot(monkeypatch, 1.0)
        c05, v05, s05, empty05, top05 = await _snapshot(monkeypatch, 0.5)

        print("TOP5 at 1.0:", top10)
        print("TOP5 at 0.5:", top05)
        print("screen styles.background 0.5 vs 1.0:", s05, "vs", s10)
        print("transparent widgets at 0.5:", empty05)

        backdrop = v05["background"]
        expected = {
            key: _blend_hex(v10[key], backdrop, 0.5) for key in ("surface", "panel", "boost")
        }
        painted = {hex_: c05.get(hex_, 0) for hex_ in expected.values()}
        print("expected blended -> painted cells:", painted)
        blended_cells = sum(painted.values())

        if s05 == s10:
            print(
                "CAUSE: Screen background is identical at 0.5 and 1.0 ->",
                s05,
                "| top painted colour equals:",
                bool(top05 and top10 and top05[0][0] == top10[0][0]),
            )

        assert blended_cells > 0, (
            f"ZERO cells painted with blended backgrounds {expected}; "
            f"top painted backgrounds at 0.5: {top05}; transparent widgets: "
            f"{empty05}"
        )
