"""The Dashboard header must show the live proxy state, not a stale push.

The owner saw the dashboard claim the proxy was stopped while it was actually running. `update_proxy_status` is pushed
from the app, and it silently did nothing while the Dashboard was unmounted (lazy screens), so
the header kept the previous state. `header_spec` now reads the running proxy object.
"""

from __future__ import annotations

import types

from pentool.tui.screens.dashboard.screen import DashboardScreen


def _screen(pushed: tuple[bool, int]) -> DashboardScreen:
    screen = object.__new__(DashboardScreen)
    screen._header_proxy = pushed
    screen._header_scan = (False, 0)
    screen._req_history = []
    return screen


def _fake_app(running: bool = True, port: int = 9091):
    return types.SimpleNamespace(
        _proxy=types.SimpleNamespace(is_running=running, port=port),
        _cfg=types.SimpleNamespace(proxy_port=8080),
    )


def test_running_proxy_is_shown_even_when_the_push_was_missed(monkeypatch) -> None:
    screen = _screen((False, 8080))  # the stale value the push left behind
    monkeypatch.setattr(DashboardScreen, "app", property(lambda _self: _fake_app()), raising=False)

    spec = screen.header_spec()

    assert spec.state, "у дашборда должна быть кнопка состояния прокси"
    assert "9091" in spec.state[0].label and "●" in spec.state[0].label
    assert spec.state[0].enabled is True


def test_stopped_proxy_is_shown_as_stopped(monkeypatch) -> None:
    screen = _screen((True, 8080))  # stale "running"
    monkeypatch.setattr(DashboardScreen, "app", property(lambda _self: _fake_app(running=False)), raising=False)

    spec = screen.header_spec()

    assert spec.state[0].label == "○ Proxy"
    assert spec.state[0].enabled is False


def test_without_an_app_the_last_pushed_state_is_used(monkeypatch) -> None:
    """Bare screens in tests have no app: keep the pushed value instead of guessing."""
    screen = _screen((True, 8081))
    monkeypatch.setattr(DashboardScreen, "app", property(lambda _self: None), raising=False)

    spec = screen.header_spec()

    assert "8081" in spec.state[0].label

def test_running_scan_is_shown_from_the_activity_registry(monkeypatch) -> None:
    """Scan state is a push too: the registry is the live source, so a scan started while the
    Dashboard was unmounted still shows up."""
    from pentool.core.activity import get_activity_state

    screen = _screen((False, 8080))
    state = get_activity_state()
    state.set("scanner", True)
    try:
        spec = screen.header_spec()
    finally:
        state.set("scanner", False)

    assert any("scan" in counter for counter in spec.counters), (
        f"запущенный скан не виден в шапке дашборда: {spec.counters}"
    )
