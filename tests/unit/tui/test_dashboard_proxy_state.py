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
