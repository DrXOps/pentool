"""The activity strip must not blink in unison: each glyph has its own phase.

The owner reported that the activity indicators blink in unison, which reads as one synchronized
alarm rather than as separate processes. All active glyphs used one clock phase, so with the
proxy + scanner running the whole strip flashed together. The glyphs now keep the same 2 Hz
rhythm with a one-half-cycle offset per glyph; the explicit (snapshot) phase stays uniform so
the baseline remains deterministic.

The tests drive `_apply_blink` on a detached indicator with recording glyphs: the blink itself
is a pure CSS-class decision, no mounting or timers are needed.
"""

from __future__ import annotations

from pentool.tui.widgets import activity_indicator as activity_module
from pentool.tui.widgets.activity_indicator import ActivityIndicator, _Tracked


class _Glyph:
    """Records the CSS classes the indicator sets on one glyph."""

    def __init__(self) -> None:
        self.classes: set[str] = set()

    def set_class(self, on: bool, cls: str) -> None:
        if on:
            self.classes.add(cls)
        else:
            self.classes.discard(cls)


class _Harness:
    def __init__(self) -> None:
        self.indicator = ActivityIndicator(app_ref=object())
        self.glyphs = {"proxy": _Glyph(), "scanner": _Glyph()}
        self.indicator._checkers = [
            _Tracked("proxy", "🌐", "Proxy", lambda: True),
            _Tracked("scanner", "🔍", "Scanner", lambda: True),
        ]
        self.indicator._active_state = {"proxy": True, "scanner": True}
        self.indicator.query_one = self._query_one  # type: ignore[method-assign]

    def _query_one(self, selector: str, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        key = selector.rsplit("-", 1)[-1]
        return self.glyphs[key]


def test_neighbouring_glyphs_blink_out_of_phase(monkeypatch) -> None:
    monkeypatch.setattr(activity_module.time, "monotonic", lambda: 0.0)
    harness = _Harness()
    harness.indicator._apply_blink()

    proxy = harness.glyphs["proxy"].classes
    scanner = harness.glyphs["scanner"].classes
    assert "active-on" in proxy or "active-off" in proxy
    assert ("active-on" in proxy) != ("active-on" in scanner), (
        "соседние индикаторы мигают в фазе — полоса выглядит как одна синхронная тревога"
    )


def test_phase_flips_on_the_next_half_cycle(monkeypatch) -> None:
    harness = _Harness()
    monkeypatch.setattr(activity_module.time, "monotonic", lambda: 0.0)
    harness.indicator._apply_blink()
    first = set(harness.glyphs["proxy"].classes)

    monkeypatch.setattr(activity_module.time, "monotonic", lambda: 0.25)  # one half-cycle
    harness.indicator._apply_blink()
    second = set(harness.glyphs["proxy"].classes)

    assert ("active-on" in first) != ("active-on" in second), "фаза не переключилась"


def test_explicit_phase_stays_uniform() -> None:
    """Snapshot mode passes the phase explicitly: every glyph must then use it verbatim."""
    harness = _Harness()
    harness.indicator._apply_blink(blink_on=True)

    assert "active-on" in harness.glyphs["proxy"].classes
    assert "active-on" in harness.glyphs["scanner"].classes


def test_idle_glyphs_do_not_blink(monkeypatch) -> None:
    monkeypatch.setattr(activity_module.time, "monotonic", lambda: 0.0)
    harness = _Harness()
    harness.indicator._active_state = {"proxy": True, "scanner": False}
    harness.indicator._apply_blink()

    scanner = harness.glyphs["scanner"].classes
    assert "idle" in scanner
    assert "active-on" not in scanner and "active-off" not in scanner
