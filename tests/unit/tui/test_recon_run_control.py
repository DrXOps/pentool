"""Recon run control: Stop really cancels the worker, Pause gates the same run.

The old screen looked the worker up with `self._workers.get(name)` - Textual's
`WorkerManager` has no `get`, the AttributeError went to the log and the run
kept sending requests. Pause only flipped a flag that the running coroutine
never checked, and Resume started a second full run.
"""

from __future__ import annotations

import types
from pathlib import Path

import pytest

PRO = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "recon" / "screen.py"

pytestmark = pytest.mark.skipif(not PRO.is_file(), reason="PRO tree not checked out")

if PRO.is_file():
    from pentool.tui.screens.recon.screen import ReconScreen


class _Worker:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _Control:
    def __init__(self) -> None:
        self.stopped = 0
        self.paused = 0
        self.resumed = 0

    def stop(self) -> None:
        self.stopped += 1

    def pause(self) -> None:
        self.paused += 1

    def resume(self) -> None:
        self.resumed += 1


def _screen() -> tuple[ReconScreen, dict]:
    screen = object.__new__(ReconScreen)
    screen._recon_active = False
    screen._recon_paused = False
    screen._req_count = 0
    screen._req_timer = None
    screen._recon_worker = None
    screen._runner = None
    control = _Control()
    worker = _Worker()
    screen._runner = types.SimpleNamespace(control=control, last_report=None, request_count=0)
    screen._recon_worker = worker
    screen._update_status = lambda *_a, **_k: None  # type: ignore[method-assign]
    screen._update_req_label = lambda: None  # type: ignore[method-assign]
    screen._set_running_state = lambda *_a, **_k: None  # type: ignore[method-assign]
    screen._refresh_header_now = lambda: None  # type: ignore[method-assign]
    screen._show_partial_results = lambda: None  # type: ignore[method-assign]
    screen.query_one = lambda *_a, **_k: types.SimpleNamespace(progress=0)  # type: ignore[method-assign]
    return screen, {"control": control, "worker": worker}


def test_stop_signals_the_runner_and_cancels_the_worker(monkeypatch) -> None:  # noqa: ANN001
    screen, parts = _screen()
    screen._recon_active = True
    monkeypatch.setattr("pentool.core.activity.set_activity", lambda *_a, **_k: None)

    screen.action_stop()

    assert parts["control"].stopped == 1, "the runner was not told to stop"
    assert parts["worker"].cancelled is True, "the discovery worker was not cancelled"
    assert screen._recon_active is False
    assert screen._runner is None


def test_pause_and_resume_use_the_run_control_not_a_new_run(monkeypatch) -> None:  # noqa: ANN001
    screen, parts = _screen()
    screen._recon_active = True
    monkeypatch.setattr("pentool.core.activity.set_activity", lambda *_a, **_k: None)
    monkeypatch.setattr(
        type(screen),
        "app",
        property(lambda _self: types.SimpleNamespace(notify=lambda *_a, **_k: None)),
        raising=False,
    )
    started: list = []
    screen.run_worker = lambda *_a, **_k: started.append(1)  # type: ignore[method-assign]

    screen.action_toggle_pause()
    assert screen._recon_paused is True
    assert parts["control"].paused == 1

    screen.action_toggle_pause()
    assert screen._recon_paused is False
    assert parts["control"].resumed == 1
    assert started == [], "Resume started a second discovery run instead of resuming the first"


def test_reload_clears_the_previous_project_state() -> None:
    import asyncio

    screen = object.__new__(ReconScreen)
    screen._recon_active = False
    screen._recon_paused = False
    screen._req_count = 5
    screen._req_timer = None
    screen._recon_worker = None
    screen._control = None
    screen._runner = types.SimpleNamespace(control=_Control(), last_report=None, request_count=5)
    screen._discovery_report = object()
    screen._current_domain = "old.example.com"
    screen._run_phases = {"subdomains": True}
    screen._paint_sig = {"subdomains": (1, 1)}
    screen._subdomain_rows = [object()]
    screen._endpoint_rows = [object()]
    screen._real_ip_results = ["x"]
    screen._fuzz_results = ["y"]
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(type(screen), "is_mounted", property(lambda _self: False), raising=False)

    try:
        asyncio.run(screen.reload_from_project("/tmp/new.db"))
    finally:
        monkeypatch.undo()

    assert screen._discovery_report is None
    assert screen._current_domain == ""
    assert screen._run_phases is None
    assert screen._req_count == 0
    assert screen._subdomain_rows == []
    assert screen._endpoint_rows == []
    assert screen._recon_active is False


def test_a_running_discovery_keeps_its_screen_mounted() -> None:
    """Switching modules mid-run must not unmount Recon and cancel the discovery."""
    screen = object.__new__(ReconScreen)
    screen._recon_active = False
    assert screen.keeps_running() is False

    screen._recon_active = True
    assert screen.keeps_running() is True, "a running Recon would be dropped on module switch"
