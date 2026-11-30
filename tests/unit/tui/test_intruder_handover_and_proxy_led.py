"""Owner list: sorting state, Send-to-Intruder hand-over, dashboard proxy LED.

- Sorting crashed with `AttributeError: 'IntruderScreen' object has no attribute '_sort_col'`
  because the arrows state lived only in the mixin `__init__`.
- "Send to Intruder" opened Intruder empty: the request was written into an editor that did
  not exist yet (the screen mounts lazily) and the failure was swallowed.
- The dashboard status card hard-coded "STOPPED" while the header read the live proxy.
"""

from __future__ import annotations

import types

import pytest
from textual.css.query import NoMatches

from pentool.tui.screens.dashboard.screen import DashboardScreen
from pentool.tui.screens.intruder.screen import IntruderScreen


def test_sorting_state_has_class_defaults() -> None:
    screen = object.__new__(IntruderScreen)

    assert screen._sort_col is None
    assert screen._sort_reverse is False


def _bare_intruder(monkeypatch) -> tuple[IntruderScreen, types.SimpleNamespace]:
    screen = object.__new__(IntruderScreen)
    screen._active_set_idx = 0
    tab = types.SimpleNamespace(tab_id="intruder-tab-1", pending_raw="", limit_note="")
    monkeypatch.setattr(IntruderScreen, "_active_tab", property(lambda _self: tab), raising=False)
    screen._clear_results = lambda: None  # type: ignore[method-assign]
    screen._update_payload_select = lambda *a, **k: None  # type: ignore[method-assign]
    screen._highlight_nth_marker = lambda *a, **k: None  # type: ignore[method-assign]
    screen.query_one = lambda *a, **k: types.SimpleNamespace()  # type: ignore[method-assign]
    return screen, tab


def test_handover_is_kept_until_the_editor_mounts(monkeypatch) -> None:
    screen, tab = _bare_intruder(monkeypatch)

    def not_mounted(*_a, **_k):
        raise NoMatches("template panel not mounted yet")

    screen._template_editor = not_mounted  # type: ignore[method-assign]

    screen.load_request("GET /from-proxy HTTP/1.1")

    assert tab.pending_raw == "GET /from-proxy HTTP/1.1", "запрос потерян — интрудер откроется пустым"


def _dashboard(monkeypatch, running: bool, port: int) -> DashboardScreen:
    screen = object.__new__(DashboardScreen)
    screen._header_proxy = (False, 8080)
    fake_app = types.SimpleNamespace(
        _proxy=types.SimpleNamespace(is_running=running, port=port),
        _cfg=types.SimpleNamespace(proxy_port=8080),
    )
    monkeypatch.setattr(DashboardScreen, "app", property(lambda _self: fake_app), raising=False)
    return screen


@pytest.mark.parametrize(("running", "expected"), [(True, ":9099"), (False, "STOPPED")])
def test_status_card_uses_the_live_proxy_state(monkeypatch, running: bool, expected: str) -> None:
    screen = _dashboard(monkeypatch, running, 9099)

    markup = screen._proxy_led_markup()

    assert expected in markup
