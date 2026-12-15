"""Recon screen: results survive remounts, partial runs are visible, one header copy.

Owner reports (2026-12-04):
  * results are not saved when switching to another tab/module;
  * subdomains/endpoints appear in the recon log but not in the tables;
  * the DNS bypass button is drawn twice (screen toolbar + module header);
  * the host field has no label;
  * Recon makes the whole interface stutter while it runs.

The screen lives in the PRO submodule; these tests use a bare screen instance with
fake tables, the same way `test_intruder_result_batching.py` does.
"""

from __future__ import annotations

import types
from pathlib import Path

import pyarrow as pa
import pytest

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "recon" / "screen.py"

# The screen lives in the private PRO submodule: the public CI clones this repo
# without it, so the module import and every test in this file must be guarded —
# the same pattern as `test_recon_stage_errors.py`.
pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")

if PRO_SCREEN.is_file():
    from pentool.tui.screens.recon.screen import _RECON_SNAPSHOTS, ReconScreen


class _Table:
    def __init__(self) -> None:
        self.arrows: list[pa.Table] = []

    def set_data(self, arrow: pa.Table) -> None:
        self.arrows.append(arrow)


class _Static:
    def __init__(self) -> None:
        self.value: str | None = None

    def update(self, value: str) -> None:
        self.value = value


class _Timer:
    def __init__(self) -> None:
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class _FakeApp:
    def __init__(self, db_path: str = "/tmp/recon-test.db") -> None:
        self.db_path = db_path


class _FakeInput:
    def __init__(self, value: str = "") -> None:
        self.value = value


def _report(*, subdomains: int = 0, endpoints: int = 0, real_ips: int = 0, fuzz: int = 0, errors=()):  # noqa: ANN001, ANN202
    """A report-shaped object with the attributes the display path reads."""
    sd = [
        types.SimpleNamespace(
            host=f"h{i}.example.com", ip="1.2.3.4", cdn="", alive=True, in_scope=True, found_by="crt.sh"
        )
        for i in range(subdomains)
    ]
    ep = [
        types.SimpleNamespace(
            path=f"/p{i}",
            method="GET",
            status=200,
            content_length=10,
            content_type="text/html",
            host="h.example.com",
            is_alive=True,
        )
        for i in range(endpoints)
    ]
    rip = [
        types.SimpleNamespace(domain="h.example.com", cdn="cf", real_ip="5.6.7.8", evidence="dns", alt_hosts=[])
        for _ in range(real_ips)
    ]
    fz = [
        types.SimpleNamespace(
            endpoint=f"/p{i}", param="q", value="x", fuzzed_status=200, fuzzed_size=10, response_diff="+1"
        )
        for i in range(fuzz)
    ]
    return types.SimpleNamespace(subdomains=sd, endpoints=ep, real_ips=rip, param_fuzz=fz, errors=list(errors))


def _bare_screen(db_path: str = "/tmp/recon-test.db"):  # noqa: ANN202
    screen = object.__new__(ReconScreen)
    screen._runner = None
    screen._req_count = 0
    screen._subdomain_rows = []
    screen._endpoint_rows = []
    screen._real_ip_results = []
    screen._fuzz_results = []
    screen._paint_sig = {}
    screen._last_partial_paint = 0.0
    screen._current_domain = ""
    screen._discovery_report = None
    screen._req_timer = None
    tables = {
        "#recon-subdomains-table": _Table(),
        "#recon-endpoints-table": _Table(),
        "#recon-fuzz-table": _Table(),
        "#recon-realip-content": _Static(),
        "#recon-domain": _FakeInput(),
        "#recon-dns-bypass": types.SimpleNamespace(variant=None, label=None),
        "#recon-log": types.SimpleNamespace(write=lambda _text: None),
        "#recon-progress": types.SimpleNamespace(progress=0, total=100),
    }

    def query_one(selector, *_a, **_k):  # noqa: ANN001, ANN202
        try:
            return tables[selector]
        except KeyError:
            raise AssertionError(f"unexpected query {selector!r}") from None

    screen.query_one = query_one  # type: ignore[method-assign]
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(type(screen), "is_mounted", property(lambda _self: True), raising=False)
    monkeypatch.setattr(type(screen), "app", property(lambda _self: _FakeApp(db_path)), raising=False)
    return screen, tables, monkeypatch


@pytest.fixture(autouse=True)
def _clean_snapshots():
    _RECON_SNAPSHOTS.clear()
    yield
    _RECON_SNAPSHOTS.clear()


def test_header_spec_has_no_dns_bypass_action() -> None:
    """The button lives in the screen toolbar; the header copy was a duplicate."""
    screen = object.__new__(ReconScreen)
    screen._recon_active = False
    screen._recon_paused = False
    screen._req_count = 0

    spec = screen.header_spec()

    assert spec.actions == ()
    assert [action.action for action in spec.state] == ["start", "stop"]


def test_results_are_painted_and_survive_a_remount() -> None:
    screen, tables, monkeypatch = _bare_screen()
    try:
        screen._current_domain = "example.com"
        report = _report(subdomains=2, endpoints=3, real_ips=1, fuzz=1)

        screen._display_results(report, force=True)
        assert len(tables["#recon-subdomains-table"].arrows[-1]) == 2
        assert len(tables["#recon-endpoints-table"].arrows[-1]) == 3
        assert "Real IP" in (tables["#recon-realip-content"].value or "")

        # a module switch drops the screen: a fresh instance must repaint the same data
        fresh, fresh_tables, fresh_monkey = _bare_screen()
        try:
            fresh._restore_snapshot()
            assert len(fresh_tables["#recon-subdomains-table"].arrows[-1]) == 2
            assert len(fresh_tables["#recon-endpoints-table"].arrows[-1]) == 3
            assert fresh_tables["#recon-domain"].value == "example.com"
        finally:
            fresh_monkey.undo()
    finally:
        monkeypatch.undo()


def test_unchanged_results_are_not_repainted() -> None:
    screen, tables, monkeypatch = _bare_screen()
    try:
        report = _report(subdomains=1)
        screen._display_results(report)
        painted = len(tables["#recon-subdomains-table"].arrows)

        screen._display_results(report)  # nothing changed — no second Arrow build
        assert len(tables["#recon-subdomains-table"].arrows) == painted

        screen._display_results(report, force=True)  # final paint always happens
        assert len(tables["#recon-subdomains-table"].arrows) == painted + 1
    finally:
        monkeypatch.undo()


def test_stop_paints_partial_results_before_dropping_the_runner() -> None:
    screen, tables, monkeypatch = _bare_screen()
    try:
        screen._recon_active = True
        screen._recon_paused = False
        screen._recon_paused = False
        screen._runner = types.SimpleNamespace(last_report=_report(subdomains=1, endpoints=1))
        screen._update_status = lambda *_a, **_k: None  # type: ignore[method-assign]
        screen._update_req_label = lambda: None  # type: ignore[method-assign]
        screen._set_running_state = lambda *_a, **_k: None  # type: ignore[method-assign]
        screen._refresh_header_now = lambda: None  # type: ignore[method-assign]
        monkeypatch.setattr("pentool.core.activity.set_activity", lambda *_a, **_k: None)

        screen.action_stop()

        assert len(tables["#recon-subdomains-table"].arrows) == 1, "partial subdomains were dropped"
        assert len(tables["#recon-endpoints-table"].arrows) == 1, "partial endpoints were dropped"
        assert screen._runner is None
    finally:
        monkeypatch.undo()


def test_start_replaces_the_counter_timer(monkeypatch) -> None:  # noqa: ANN001
    """Repeated Start must not stack intervals (one more label update per second each)."""
    screen = object.__new__(ReconScreen)
    screen._recon_active = False
    screen._recon_paused = False
    screen._req_count = 0
    screen._run_phases = None
    screen._paint_sig = {}
    screen._last_partial_paint = 0.0
    screen._req_timer = None
    timers: list[_Timer] = []
    screen.query_one = lambda *_a, **_k: _FakeInput("example.com")  # type: ignore[method-assign]
    screen.set_interval = lambda *_a, **_k: timers.append(_Timer()) or timers[-1]  # type: ignore[method-assign]
    screen._build_runner = lambda *_a, **_k: types.SimpleNamespace(_request_count=0)  # type: ignore[method-assign]

    def _run_worker(coro, **_kw):  # noqa: ANN001, ANN202
        close = getattr(coro, "close", None)
        if callable(close):
            close()  # the test never runs the worker; do not leak a coroutine

    screen.run_worker = _run_worker  # type: ignore[method-assign]
    screen._update_req_label = lambda: None  # type: ignore[method-assign]
    screen._set_running_state = lambda *_a, **_k: None  # type: ignore[method-assign]
    monkeypatch.setattr(ReconScreen, "app", property(lambda _self: _FakeApp()))

    screen.action_start()
    screen._recon_active = False
    screen.action_start()

    assert len(timers) == 2
    assert timers[0].stopped is True, "the previous counter interval kept ticking"
    assert timers[1].stopped is False


async def test_host_label_comes_before_the_target_field() -> None:
    """Owner request: the field is the target, so a "Host:" label sits in front of it."""
    from textual.app import App, ComposeResult
    from textual.widgets import Label

    class _App(App):
        def compose(self) -> ComposeResult:
            yield ReconScreen()

    app = _App()
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        toolbar = app.query_one(ReconScreen).query_one("#recon-toolbar")
        first, second = toolbar.children[0], toolbar.children[1]
        assert isinstance(first, Label)
        assert "Host:" in str(first.render())
        assert getattr(second, "id", "") == "recon-domain"


def test_recon_findings_are_batched_for_the_dashboard_feed() -> None:
    """One feed line per endpoint made the TUI stutter during a run."""
    from pentool.tui.app import PentoolApp

    app = object.__new__(PentoolApp)
    app._recon_feed_pending = []
    app._recon_feed_timer = None
    timers: list[object] = []
    lines: list[str] = []

    class _Dashboard:
        def log_activity(self, message: str, level: str = "info") -> None:
            lines.append(message)

    app.mark_screen_stale = lambda _module: None  # type: ignore[method-assign]
    app.require_module_screen = lambda _module: _Dashboard()  # type: ignore[method-assign]
    app._target_refresh_timer = None
    app.set_timer = lambda delay, callback: (  # type: ignore[method-assign]
        timers.append((delay, callback)),
        object(),
    )[1]

    event = types.SimpleNamespace(method="GET", host="h.example.com", path="/a")
    for i in range(25):
        event.path = f"/a{i}"
        app._on_bus_recon_discovered(event)

    assert lines == [], "the feed must not be written per endpoint"
    feed_timers = [entry for entry in timers if entry[1] == app._flush_recon_feed]
    assert len(feed_timers) == 1, "one feed flush per window"
    assert len(timers) == 2, "feed flush + one Target tree repaint for the whole burst"

    app._flush_recon_feed()

    assert len(lines) == 21, "20 lines plus the '…more' summary"
    assert "more recon findings" in lines[-1]
    assert app._recon_feed_pending == []
