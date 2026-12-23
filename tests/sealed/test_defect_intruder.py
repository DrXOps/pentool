"""Sealed acceptance tests for DEFECT-INTRUDER-1: Intruder attack controls, payload loading,
AI sync, result buttons and payload dedupe (SPEC DEFECT-INTRUDER.md §11.1).

Contract under test:
- D1: clicking Load opens the file dialog and loads payloads without crashing; missing files
  report an error and keep the existing set; a load in progress warns; PayloadSources works
  with a host whose `_active_tab` is a property.
- O1: the per-tab Threads/Delay inputs reach IntruderConfig (with the FREE clamps).
- D2/D3: the tab's primary control starts, pauses and resumes the attack; AttackRunner.resume
  resumes a paused attack without starting a new one; `_header_start_or_resume` is state-aware.
- D4: toggling AI in Settings reaches the mounted Intruder screen; `_sync_ai_ui` iterates the
  panel states with the legacy `_tabs` fallback.
- D5: `result_count` is derived from `all_results`, enables Clear/Export while rows arrive, and
  Clear empties the table, resets the count and keeps the `§` markers.
- D6: `load_payloads_from_file` dedupes first-seen order; loading into an existing list skips
  present values; the streamed FilePayloadSource stays verbatim (duplicates kept by design).
"""

from __future__ import annotations

import asyncio
import types

import pytest
from textual.widgets import Input, ListView, Static, Switch, TabbedContent

from pentool.api.intruder_api import IntruderAPI
from pentool.core.event_bus import reset_event_bus
from pentool.modules.intruder import FilePayloadSource, load_payloads_from_file
from pentool.tui.app import PentoolApp
from pentool.tui.dialogs.file_selector import FileSelectorDialog
from pentool.tui.dialogs.intruder_generate import GenerateDialog
from pentool.tui.dialogs.intruder_smart_payloads import SmartPayloadsDialog
from pentool.tui.screens.intruder.attack_runner import AttackRunner
from pentool.tui.screens.intruder.payload_sources import PayloadSources
from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState
from pentool.tui.screens.settings.screen import SettingsScreen
from pentool.tui.widgets.toolbar_button import ToolbarButton
from pentool.utils.parser import ParsedRequest, ParsedResponse

TEMPLATE = "GET /?id=§1§ HTTP/1.1\r\nHost: target.test\r\n\r\n"


# ── Offline boundaries for Pilot runs (mirrors tests/e2e/conftest.py) ─────────


@pytest.fixture(autouse=True)
def _offline_tui_boundaries(monkeypatch, tmp_path):
    """Keep Pilot runs offline and isolated: no CA keygen, no update HTTP, no signal
    handlers, no background sqlite connections, no project-DB tab restore."""
    from pentool.core.config import Config, override_config
    from pentool.core.updater import UpdateInfo

    async def _instant_update_check(*args, **kwargs):
        return UpdateInfo(has_update=False, latest_version="0.0.0", url="")

    async def _noop_init_storage(self):
        self._storage_ready = False

    async def _noop_ensure_open(self):
        return False

    cfg = Config(
        db_path=str(tmp_path / "sealed.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19094,
        check_updates=False,
        recent_projects=[],
    )
    with override_config(cfg):
        monkeypatch.setattr(
            "pentool.utils.cert.load_or_create_ca",
            lambda *args, **kwargs: ("/tmp/fake_ca.crt", "/tmp/fake_ca.key"),
        )
        monkeypatch.setattr("pentool.core.updater.check_update_async", _instant_update_check)
        monkeypatch.setattr("pentool.tui.app.PentoolApp._setup_signal_handlers", lambda self: None)
        monkeypatch.setattr("pentool.services.proxy_service.ProxyService.init_storage", _noop_init_storage)
        monkeypatch.setattr(
            "pentool.storage.base_sqlite_storage.BaseSqliteStorage.ensure_open",
            _noop_ensure_open,
        )
        yield


# ── Shared helpers (copied from the Intruder e2e files) ───────────────────────


class _FakeClient:
    """Offline HTTP transport: records parsed requests and answers 200 OK."""

    def __init__(self, delay: float = 0.05) -> None:
        self.requests: list[ParsedRequest] = []
        self.delay = delay

    async def send(self, req: ParsedRequest) -> ParsedResponse:
        self.requests.append(req)
        if self.delay:
            await asyncio.sleep(self.delay)
        return ParsedResponse(
            status=200,
            headers={"Content-Type": "text/plain"},
            body=f"ok:{req.path}",
        )


async def _settle(pilot, frames: int = 120, until=None, delay: float = 0.05) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause(delay)


def _render_text(widget) -> str:
    rendered = widget.render()
    return str(getattr(rendered, "plain", rendered))


def _modal(app, cls):
    return next((screen for screen in app.screen_stack if isinstance(screen, cls)), None)


def _toast_texts(app, severity: str | None = None) -> list[str]:
    from textual.widgets._toast import Toast

    texts: list[str] = []
    for toast in app.query(Toast):
        if severity is not None and f"-{severity}" not in toast.classes:
            continue
        texts.append(_render_text(toast))
    return texts


async def _open_intruder(pilot) -> tuple[IntruderScreen, str]:
    app = pilot.app
    app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("I")
    screen = None
    for _ in range(150):
        await pilot.pause()
        hits = app.query(IntruderScreen)
        if hits:
            screen = hits.first()
            break
    assert screen is not None, "IntruderScreen did not mount after the I hotkey"
    tab_id = ""
    for _ in range(250):
        await pilot.pause()
        tab = screen._active_tab
        tab_id = screen._active_tab_id or ""
        if (
            tab is not None
            and tab_id
            and screen.query(f"#results-table-{tab_id}")
            and screen.query(f"#btn-tab-start-{tab_id}")
        ):
            break
    tab = screen._active_tab
    assert tab is not None and tab_id, "Intruder did not mount with an active tab"
    assert screen.query(f"#results-table-{tab_id}"), "the Intruder tab body did not mount"
    return screen, tab_id


async def _set_template(screen: IntruderScreen, pilot, tab_id: str, template: str) -> None:
    tab = screen._tc_panel.get_state(tab_id)
    assert tab is not None
    editor = screen._template_editor(tab).content_widget
    editor.load_text(template)
    await _settle(pilot, 80, until=lambda: editor.text == template)
    assert editor.text == template, f"template not loaded: {editor.text!r}"


async def _generate_numeric(app, pilot, screen: IntruderScreen, tab_id: str, count: int) -> None:
    await pilot.click(f"#btn-payload-generate-{tab_id}")
    dialog = None
    for _ in range(120):
        await pilot.pause()
        dialog = _modal(app, GenerateDialog)
        if dialog is not None:
            break
    assert dialog is not None, "Generate dialog did not open"
    dialog.query_one("#gen-start", Input).value = "1"
    dialog.query_one("#gen-end", Input).value = str(count + 1)
    dialog.query_one("#gen-step", Input).value = "1"
    await pilot.pause()
    await pilot.click(dialog.query_one("#btn-gen-ok"))
    await _settle(pilot, 150, until=lambda: _modal(app, GenerateDialog) is None)
    assert _modal(app, GenerateDialog) is None, "Generate dialog did not close"
    tab = screen._tc_panel.get_state(tab_id)
    assert tab is not None
    await _settle(pilot, 100, until=lambda: bool(tab.payload_sources) and len(tab.payload_sources[0]) == count)
    assert len(list(tab.payload_sources[0])) == count


def _install_client(screen: IntruderScreen, client: _FakeClient) -> None:
    """Inject the fake HTTP transport through the real IntruderAPI seam."""
    screen._api = IntruderAPI(db_path="", http_client=client)


def _table(screen: IntruderScreen, tab_id: str):
    return screen.query_one(f"#results-table-{tab_id}")


def _payload_list(screen: IntruderScreen, tab_id: str) -> ListView:
    return screen.query_one(f"#payload-list-{tab_id}", ListView)


def _counter_text(screen: IntruderScreen, tab_id: str) -> str:
    return _render_text(screen.query_one(f"#payload-count-label-{tab_id}", Static))


async def _choose_file(app, pilot, tab_id: str, path: str) -> None:
    """Click the tab's Load button, drive the file dialog and confirm the typed path."""
    await pilot.click(f"#btn-payload-load-{tab_id}")
    dialog = None
    for _ in range(120):
        await pilot.pause()
        if app._exception is not None:
            raise AssertionError(f"clicking Load crashed the app: {app._exception!r}")
        dialog = _modal(app, FileSelectorDialog)
        if dialog is not None:
            break
    assert dialog is not None, "FileSelectorDialog did not open"
    dialog.query_one("#filename-input", Input).value = path
    await pilot.pause()
    await pilot.click(dialog.query_one("#btn-ok"))
    await _settle(pilot, 150, until=lambda: _modal(app, FileSelectorDialog) is None)
    assert _modal(app, FileSelectorDialog) is None, "FileSelectorDialog did not close"


# ── D1 / D6 unit-level helpers ────────────────────────────────────────────────


class _Stub:
    """Permissive host stub: records calls and accepts any attribute chain."""

    def __init__(self, name: str, calls: list) -> None:
        self._name = name
        self._calls = calls

    def __call__(self, *args, **kwargs):
        self._calls.append((self._name, args, kwargs))
        for arg in args:
            if asyncio.iscoroutine(arg):
                arg.close()
        return None

    def __getattr__(self, item: str) -> "_Stub":
        return _Stub(f"{self._name}.{item}", self._calls)


class _PayloadHost:
    """Host whose `_active_tab` is a property (the PayloadHost contract)."""

    def __init__(self, tab) -> None:
        self._tab = tab
        self.calls: list = []
        self.dialogs: list = []

    @property
    def _active_tab(self):
        return self._tab

    def push_screen(self, dialog, callback=None):
        self.dialogs.append((dialog, callback))
        return None

    def __getattr__(self, name: str) -> _Stub:
        return _Stub(name, self.calls)


# ══════════════════════════════════════════════════════════════════════════════
# D1 — payload Load crash (SPEC §4)
# ══════════════════════════════════════════════════════════════════════════════


async def test_payload_sources_host_exposes_active_tab_as_property(tmp_path) -> None:
    """PayloadSources works with a host whose `_active_tab` is a property (or None)."""
    path = tmp_path / "dedupe.txt"
    path.write_text("a\nb\na\n", encoding="utf-8")
    tab = types.SimpleNamespace(
        tab_id="t-1",
        payload_sources=[[]],
        active_set_idx=0,
        payload_load_in_progress=False,
    )
    host = _PayloadHost(tab)
    sources = PayloadSources(host)

    sources.pick_and_load()
    assert len(host.dialogs) == 1, "pick_and_load did not open the file dialog"
    assert host.dialogs[0][0].__class__.__name__ == "FileSelectorDialog"

    await sources.load(str(path), 0)
    await sources.load_eager(str(path), 0)
    assert list(tab.payload_sources[0]) == ["a", "b"], (
        f"load_eager did not load the unique payloads: {tab.payload_sources[0]!r}"
    )
    await sources.load_streamed(str(path), 0, 1024)
    assert list(tab.payload_sources[0]) == ["a", "b", "a"], "load_streamed lost its verbatim line stream"
    sources._show_count_progress(0, 3, 10, 30)
    assert list(tab.payload_sources[0]) == ["a", "b", "a"], "progress reporting changed the payload set"

    none_host = _PayloadHost(None)
    PayloadSources(none_host).pick_and_load()
    assert none_host.dialogs == [], "pick_and_load opened a dialog without an active tab"


async def test_click_load_button_opens_dialog_and_loads_file(tmp_path) -> None:
    """Clicking Load opens the dialog and loads the typed file into the active set."""
    reset_event_bus()
    path = tmp_path / "load.txt"
    path.write_text("p1\np2\np3\np4\n", encoding="utf-8")
    app = PentoolApp()
    async with app.run_test(size=(180, 48), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        await _choose_file(app, pilot, tab_id, str(path))
        tab = screen._tc_panel.get_state(tab_id)
        assert tab is not None
        await _settle(pilot, 200, until=lambda: bool(tab.payload_sources) and len(tab.payload_sources[0]) == 4)
        assert list(tab.payload_sources[0]) == ["p1", "p2", "p3", "p4"], f"loaded payloads: {tab.payload_sources[0]!r}"
        assert len(_payload_list(screen, tab_id).children) == 4, "the payload list does not show one row per payload"
        await _settle(pilot, 100, until=lambda: "4 line(s)" in _counter_text(screen, tab_id))
        assert "4 line(s)" in _counter_text(screen, tab_id), _counter_text(screen, tab_id)
        assert "Loaded 4 payloads" in " ".join(_toast_texts(app)), f"no Loaded toast: {_toast_texts(app)!r}"
        assert app._exception is None


async def test_load_missing_file_reports_error_and_keeps_payloads(tmp_path) -> None:
    """A missing file reports an error toast and leaves the existing payload list unchanged."""
    reset_event_bus()
    good = tmp_path / "good.txt"
    good.write_text("p1\np2\np3\np4\n", encoding="utf-8")
    missing = tmp_path / "missing.txt"
    app = PentoolApp()
    async with app.run_test(size=(180, 48), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        await _choose_file(app, pilot, tab_id, str(good))
        tab = screen._tc_panel.get_state(tab_id)
        assert tab is not None
        await _settle(pilot, 200, until=lambda: bool(tab.payload_sources) and len(tab.payload_sources[0]) == 4)
        before = list(tab.payload_sources[0])
        assert before == ["p1", "p2", "p3", "p4"]

        await _choose_file(app, pilot, tab_id, str(missing))
        await _settle(pilot, 200, until=lambda: bool(_toast_texts(app, "error")))
        errors = " ".join(_toast_texts(app, "error"))
        assert "Failed to load payload file" in errors, f"missing error notification: {errors!r}"
        assert list(tab.payload_sources[0]) == before, "the payload list changed after a failed load"
        assert len(_payload_list(screen, tab_id).children) == 4
        assert "4 line(s)" in _counter_text(screen, tab_id), _counter_text(screen, tab_id)
        assert app._exception is None


async def test_load_while_loading_warns_and_opens_no_dialog() -> None:
    """Load while a load is in progress shows the warning toast and opens no dialog."""
    reset_event_bus()
    app = PentoolApp()
    async with app.run_test(size=(180, 48), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        tab = screen._tc_panel.get_state(tab_id)
        assert tab is not None
        tab.payload_load_in_progress = True

        await pilot.click(f"#btn-payload-load-{tab_id}")
        for _ in range(120):
            await pilot.pause()
            if app._exception is not None:
                raise AssertionError(f"clicking Load while loading crashed the app: {app._exception!r}")
            if any("A payload file is already loading" in text for text in _toast_texts(app, "warning")):
                break
        warnings = " ".join(_toast_texts(app, "warning"))
        assert "A payload file is already loading" in warnings, f"no load-in-progress warning: {warnings!r}"
        assert _modal(app, FileSelectorDialog) is None, "a file dialog opened while a load is in progress"
        assert app._exception is None


# ══════════════════════════════════════════════════════════════════════════════
# O1 — Threads/Delay inputs reach the attack configuration (SPEC §10.1)
# ══════════════════════════════════════════════════════════════════════════════


async def test_run_attack_runner_threads_and_delay_come_from_the_tab_inputs(monkeypatch) -> None:
    """Typed Threads/Delay reach IntruderConfig; FREE clamps still apply."""
    reset_event_bus()
    captured: list = []
    original_make_attack = IntruderAPI.make_attack

    def spy_make_attack(self, config):
        captured.append(config)
        return original_make_attack(self, config)

    monkeypatch.setattr(IntruderAPI, "make_attack", spy_make_attack)
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        tab = screen._active_tab
        assert tab is not None
        await _set_template(screen, pilot, tab_id, TEMPLATE)
        await _generate_numeric(app, pilot, screen, tab_id, 2)
        _install_client(screen, _FakeClient(delay=0.02))

        screen.query_one(f"#threads-input-{tab_id}", Input).value = "3"
        screen.query_one(f"#delay-input-{tab_id}", Input).value = "250"
        await pilot.pause()
        await pilot.click(f"#btn-tab-start-{tab_id}")
        await _settle(pilot, 300, until=lambda: not tab.running and tab.attack is None and len(tab.all_results) == 2)
        assert tab.thread_count == 3, f"thread_count came from the fallback, not the tab input: {tab.thread_count}"
        assert tab.delay_ms == 250, f"delay_ms came from the fallback, not the tab input: {tab.delay_ms}"
        assert captured, "IntruderAPI.make_attack was not called"
        assert captured[-1].threads == 3, f"IntruderConfig.threads: {captured[-1].threads}"
        assert captured[-1].delay_ms == 250, f"IntruderConfig.delay_ms: {captured[-1].delay_ms}"

        # FREE clamps: 50 threads -> 5, 0 delay -> 100.
        screen.query_one(f"#threads-input-{tab_id}", Input).value = "50"
        screen.query_one(f"#delay-input-{tab_id}", Input).value = "0"
        await pilot.pause()
        await pilot.click(f"#btn-tab-start-{tab_id}")
        await _settle(pilot, 300, until=lambda: len(captured) >= 2 and not tab.running)
        assert len(captured) >= 2, "the second attack did not build a config"
        assert tab.thread_count == 5, f"FREE thread clamp not applied: {tab.thread_count}"
        assert tab.delay_ms == 100, f"FREE delay clamp not applied: {tab.delay_ms}"
        assert captured[-1].threads == 5, f"IntruderConfig.threads on FREE: {captured[-1].threads}"
        assert captured[-1].delay_ms == 100, f"IntruderConfig.delay_ms on FREE: {captured[-1].delay_ms}"
        assert app._exception is None


# ══════════════════════════════════════════════════════════════════════════════
# D2 / D3 — Pause and Resume controls (SPEC §5, §6)
# ══════════════════════════════════════════════════════════════════════════════


async def test_click_primary_control_pauses_a_running_attack() -> None:
    """Clicking the Pause-labelled primary control pauses the running attack."""
    reset_event_bus()
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        tab = screen._active_tab
        assert tab is not None
        await _set_template(screen, pilot, tab_id, TEMPLATE)
        await _generate_numeric(app, pilot, screen, tab_id, 20)
        _install_client(screen, _FakeClient(delay=0.35))
        table = _table(screen, tab_id)
        start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)

        await pilot.click(start_btn)
        await _settle(pilot, 300, until=lambda: tab.running and table.row_count >= 1)
        assert tab.running is True and table.row_count >= 1, "the attack did not start"
        assert start_btn.label == "▮▮ Pause", f"running label: {start_btn.label!r}"

        await pilot.click(start_btn)
        await _settle(pilot, 80, until=lambda: tab.paused is True)
        assert tab.paused is True, (
            f"clicking the Pause control did not pause the attack (paused={tab.paused}, label={start_btn.label!r})"
        )
        assert start_btn.label == "▶▶ Resume", f"paused label: {start_btn.label!r}"
        assert "Paused" in " ".join(_toast_texts(app)), f"no Paused toast: {_toast_texts(app)!r}"
        assert tab.running is True, "pausing must keep the attack alive, not stop it"

        # Let in-flight requests drain, then no new rows may appear while paused.
        await _settle(pilot, 12, delay=0.1)
        paused_rows = table.row_count
        await _settle(pilot, 8, delay=0.1)
        assert table.row_count == paused_rows, f"rows grew while paused: {paused_rows} -> {table.row_count}"
        assert paused_rows < 20, f"the attack finished before Pause could stop it ({paused_rows} rows)"
        assert app._exception is None


async def test_click_primary_control_resumes_a_paused_attack() -> None:
    """Clicking the Resume-labelled primary control resumes the paused attack."""
    reset_event_bus()
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        tab = screen._active_tab
        assert tab is not None
        await _set_template(screen, pilot, tab_id, TEMPLATE)
        await _generate_numeric(app, pilot, screen, tab_id, 20)
        _install_client(screen, _FakeClient(delay=0.35))
        table = _table(screen, tab_id)
        start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)

        await pilot.click(start_btn)
        await _settle(pilot, 300, until=lambda: tab.running and table.row_count >= 1)
        assert tab.running is True and table.row_count >= 1, "the attack did not start"
        screen.action_toggle_pause()
        await _settle(pilot, 80, until=lambda: tab.paused is True)
        assert tab.paused is True, "action_toggle_pause did not pause the attack"
        assert start_btn.label == "▶▶ Resume", f"paused label: {start_btn.label!r}"
        paused_rows = table.row_count

        await pilot.click(start_btn)
        await _settle(pilot, 80, until=lambda: tab.paused is False)
        assert tab.paused is False, (
            f"clicking the Resume control did not resume the attack (paused={tab.paused}, label={start_btn.label!r})"
        )
        assert start_btn.label == "▮▮ Pause", f"resumed label: {start_btn.label!r}"
        assert "Resumed" in " ".join(_toast_texts(app)), f"no Resumed toast: {_toast_texts(app)!r}"
        await _settle(pilot, 200, until=lambda: table.row_count > paused_rows)
        assert table.row_count > paused_rows, "rows did not continue after Resume"
        assert app._exception is None


async def test_primary_control_cycles_start_pause_resume_pause() -> None:
    """Three clicks cycle running -> paused -> running -> paused without a second attack."""
    reset_event_bus()
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        tab = screen._active_tab
        assert tab is not None
        await _set_template(screen, pilot, tab_id, TEMPLATE)
        # A long attack (60 payloads at 0.5 s, 5 FREE threads = 6 s) keeps the attack alive
        # across the three clicks even when the test runner is under heavy load.
        await _generate_numeric(app, pilot, screen, tab_id, 60)
        _install_client(screen, _FakeClient(delay=0.5))
        table = _table(screen, tab_id)
        start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)

        await pilot.click(start_btn)
        await _settle(pilot, 300, until=lambda: tab.running and table.row_count >= 1)
        assert tab.running is True and table.row_count >= 1, "the attack did not start"
        attack_obj = tab.attack
        assert attack_obj is not None, "the running attack is not registered on the tab"
        assert len(screen._live_attacks) == 1, "starting created more than one live attack"

        await pilot.click(start_btn)
        await _settle(
            pilot,
            200,
            until=lambda: tab.paused is True and start_btn.label == "▶▶ Resume",
        )
        assert tab.paused is True, "first click did not pause the running attack"
        assert start_btn.label == "▶▶ Resume", f"paused label: {start_btn.label!r}"
        assert tab.attack is attack_obj, "pausing replaced the attack object"
        assert len(screen._live_attacks) == 1, "pausing started a second attack"

        await pilot.click(start_btn)
        await _settle(
            pilot,
            200,
            until=lambda: tab.paused is False and start_btn.label == "▮▮ Pause",
        )
        assert tab.paused is False, "second click did not resume the paused attack"
        assert start_btn.label == "▮▮ Pause", f"resumed label: {start_btn.label!r}"
        assert tab.attack is attack_obj, "resuming replaced the attack object"
        assert len(screen._live_attacks) == 1, "resuming started a second attack"

        await pilot.click(start_btn)
        await _settle(
            pilot,
            200,
            until=lambda: tab.paused is True and start_btn.label == "▶▶ Resume",
        )
        assert tab.paused is True, "third click did not pause the resumed attack"
        assert start_btn.label == "▶▶ Resume", f"paused label: {start_btn.label!r}"
        assert tab.attack is attack_obj, "the third click replaced the attack object"
        assert len(screen._live_attacks) == 1, "the third click started a second attack"
        assert app._exception is None


class _RecordingAttack:
    """Fake attack with async resume/pause recorders."""

    def __init__(self) -> None:
        self.resumed = 0
        self.paused = 0

    async def resume(self) -> None:
        self.resumed += 1

    async def pause(self) -> None:
        self.paused += 1


class _FakeRunnerScreen:
    """Minimal screen for AttackRunner unit tests."""

    def __init__(self, tab) -> None:
        self._active_tab = tab
        self.started = 0
        self.refreshed = 0
        self.notes: list[tuple[str, dict]] = []
        self.tasks: list = []

    def refresh_header(self) -> None:
        self.refreshed += 1

    def notify_user(self, message, **kwargs) -> None:
        self.notes.append((str(message), dict(kwargs)))

    def action_start_attack(self) -> None:
        self.started += 1

    def run_worker(self, coro, *args, **kwargs):
        if asyncio.iscoroutine(coro):
            self.tasks.append(asyncio.ensure_future(coro))
        return None


async def test_attack_runner_resume_uses_attack_resume() -> None:
    """AttackRunner.resume resumes a paused attack and only starts when idle."""
    attack = _RecordingAttack()
    tab = types.SimpleNamespace(tab_id="t-1", running=True, paused=True, attack=attack)
    screen = _FakeRunnerScreen(tab)
    runner = AttackRunner(screen)
    runner.resume()
    for _ in range(5):
        await asyncio.sleep(0)
    assert attack.resumed == 1, "resume() did not call attack.resume()"
    assert screen.started == 0, "resume() called action_start_attack on a paused running attack"
    assert tab.paused is False, "resume() did not clear tab.paused"

    idle_tab = types.SimpleNamespace(tab_id="t-2", running=False, paused=False, attack=None)
    idle_screen = _FakeRunnerScreen(idle_tab)
    AttackRunner(idle_screen).resume()
    assert idle_screen.started == 1, "resume() on an idle tab must start a new attack"


def test_header_start_action_is_state_aware(monkeypatch) -> None:
    """The primary control dispatches to pause while running and to start when idle."""
    running_tab = types.SimpleNamespace(tab_id="t-1", running=True, paused=False)
    calls: list[str] = []
    with monkeypatch.context() as m:
        m.setattr(IntruderScreen, "_active_tab", property(lambda self: running_tab))
        screen = object.__new__(IntruderScreen)
        screen.action_toggle_pause = lambda: calls.append("toggle")
        screen.action_start_attack = lambda: calls.append("start")
        screen.action_resume = lambda: calls.append("resume")
        screen._header_start_or_resume()
    assert calls == ["toggle"], f"a running tab must dispatch to action_toggle_pause, got {calls}"

    idle_tab = types.SimpleNamespace(tab_id="t-2", running=False, paused=False)
    calls.clear()
    with monkeypatch.context() as m:
        m.setattr(IntruderScreen, "_active_tab", property(lambda self: idle_tab))
        screen = object.__new__(IntruderScreen)
        screen.action_toggle_pause = lambda: calls.append("toggle")
        screen.action_start_attack = lambda: calls.append("start")
        screen.action_resume = lambda: calls.append("resume")
        screen._header_start_or_resume()
    assert calls == ["start"], f"an idle tab must dispatch to action_start_attack, got {calls}"


# ══════════════════════════════════════════════════════════════════════════════
# D4 — AI sync on a mounted Intruder screen (SPEC §7)
# ══════════════════════════════════════════════════════════════════════════════


async def test_ai_toggle_in_settings_reaches_the_mounted_intruder_screen(monkeypatch) -> None:
    """Enabling AI in Settings enables Smart on the mounted Intruder screen and back."""
    from pentool.core.license import LicenseInfo

    monkeypatch.setattr(
        "pentool.core.license.get_session_license",
        lambda: LicenseInfo(valid=True, plan="pro", features=["payloads_pro"]),
    )
    reset_event_bus()
    app = PentoolApp()
    app._cfg.save = lambda: None  # in-memory config only; the isolated Config has no file
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        button = screen.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton)
        assert button.display is True
        assert button.disabled is True, "Smart must start disabled with AI off"
        assert "Settings" in button.tooltip and "AI" in button.tooltip, f"AI-off tooltip: {button.tooltip!r}"

        await pilot.press("ctrl+comma")
        settings = None
        for _ in range(150):
            await pilot.pause()
            hits = app.query(SettingsScreen)
            if hits and hits.first().query("#settings-tabs"):
                settings = hits.first()
                break
        assert settings is not None, "Settings screen did not open via ctrl+comma"
        tabs = settings.query_one("#settings-tabs", TabbedContent)
        await pilot.click(tabs.get_tab("tab-ai"))
        switch = settings.query_one("#set-ai-enabled", Switch)
        await _settle(pilot, 100, until=lambda: switch.region.width > 0)
        assert switch.region.width > 0, "AI settings tab did not open"
        assert switch.value is False, "AI switch should start off in the isolated config"
        await pilot.click(switch)
        await _settle(pilot, 150, until=lambda: app._cfg.ai_enabled is True and switch.value is True)
        assert app._cfg.ai_enabled is True, "clicking #set-ai-enabled did not enable AI"

        await pilot.press("I")
        await _settle(
            pilot,
            80,
            until=lambda: (
                bool(app.query(IntruderScreen))
                and not app.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton).disabled
            ),
        )
        button = app.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton)
        assert button.display is True
        assert button.disabled is False, f"Smart stayed disabled after enabling AI: {button.tooltip!r}"
        assert "AI" in button.tooltip or "🧠" in button.tooltip, f"enabled tooltip: {button.tooltip!r}"
        await pilot.click(button)
        await _settle(pilot, 120, until=lambda: _modal(app, SmartPayloadsDialog) is not None)
        dialog = _modal(app, SmartPayloadsDialog)
        assert dialog is not None, "clicking the active Smart button did not open the Smart Payloads dialog"
        await pilot.press("escape")
        await _settle(pilot, 80, until=lambda: _modal(app, SmartPayloadsDialog) is None)
        assert _modal(app, SmartPayloadsDialog) is None

        # Turning AI off again disables Smart on the still-mounted screen (no remount needed).
        await pilot.press("ctrl+comma")
        settings = None
        for _ in range(150):
            await pilot.pause()
            hits = app.query(SettingsScreen)
            if hits and hits.first().query("#settings-tabs"):
                settings = hits.first()
                break
        assert settings is not None, "Settings screen did not reopen via ctrl+comma"
        tabs = settings.query_one("#settings-tabs", TabbedContent)
        await pilot.click(tabs.get_tab("tab-ai"))
        switch = settings.query_one("#set-ai-enabled", Switch)
        await _settle(pilot, 100, until=lambda: switch.region.width > 0)
        await pilot.click(switch)
        await _settle(pilot, 150, until=lambda: app._cfg.ai_enabled is False and switch.value is False)
        assert app._cfg.ai_enabled is False, "clicking #set-ai-enabled did not disable AI"
        await pilot.press("I")
        await _settle(
            pilot,
            80,
            until=lambda: (
                bool(app.query(IntruderScreen))
                and app.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton).disabled
            ),
        )
        button = app.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton)
        assert button.disabled is True, "Smart stayed enabled after turning AI off"
        assert "Settings" in button.tooltip and "AI" in button.tooltip, f"AI-off tooltip: {button.tooltip!r}"
        assert app._exception is None


def test_sync_ai_ui_iterates_panel_states_with_legacy_fallback(monkeypatch) -> None:
    """_sync_ai_ui visits the panel's states and keeps the legacy _tabs fallback."""
    t1 = types.SimpleNamespace(tab_id="p-1")
    t2 = types.SimpleNamespace(tab_id="p-2")
    fake_panel = types.SimpleNamespace(all_states=[t1, t2])
    cfg = types.SimpleNamespace(ai_enabled=True)
    monkeypatch.setattr("pentool.core.config.get_config", lambda: cfg)

    seen: list[tuple[str, bool]] = []
    with monkeypatch.context() as m:
        m.setattr(IntruderScreen, "_tc_panel", property(lambda self: fake_panel))
        panel_screen = object.__new__(IntruderScreen)
        panel_screen._tabs = []
        panel_screen._sync_ai_ui_for_tab = lambda tab_id, ai_on: seen.append((tab_id, ai_on))
        panel_screen._sync_ai_ui()
    assert seen == [("p-1", True), ("p-2", True)], f"panel states were not visited: {seen}"

    legacy = object.__new__(IntruderScreen)
    legacy._tabs = [types.SimpleNamespace(tab_id="l-1"), types.SimpleNamespace(tab_id="l-2")]
    legacy_seen: list[tuple[str, bool]] = []
    legacy._sync_ai_ui_for_tab = lambda tab_id, ai_on: legacy_seen.append((tab_id, ai_on))
    legacy._sync_ai_ui()
    assert legacy_seen == [("l-1", True), ("l-2", True)], f"legacy _tabs fallback lost: {legacy_seen}"


# ══════════════════════════════════════════════════════════════════════════════
# D5 — result_count and Clear/Export buttons (SPEC §8)
# ══════════════════════════════════════════════════════════════════════════════


async def test_result_count_tracks_results_and_enables_buttons() -> None:
    """After a 2-payload attack result_count is 2, buttons enable, Clear empties the table."""
    reset_event_bus()
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        tab = screen._active_tab
        assert tab is not None
        await _set_template(screen, pilot, tab_id, TEMPLATE)
        await _generate_numeric(app, pilot, screen, tab_id, 2)
        _install_client(screen, _FakeClient(delay=0.05))
        table = _table(screen, tab_id)
        clear_btn = screen.query_one(f"#btn-tab-clear-{tab_id}", ToolbarButton)
        export_btn = screen.query_one(f"#btn-tab-export-{tab_id}", ToolbarButton)

        await pilot.click(f"#btn-tab-start-{tab_id}")
        await _settle(
            pilot,
            300,
            until=lambda: not tab.running and tab.attack is None and len(tab.all_results) == 2,
        )
        await _settle(pilot, 100, until=lambda: table.row_count == 2)
        assert table.row_count == 2, f"results table has {table.row_count} rows"
        assert tab.result_count == 2, f"result_count did not track the results: {tab.result_count}"
        assert "2 req" in screen.header_spec().counters, f"header counters: {screen.header_spec().counters!r}"
        assert clear_btn.disabled is False, "Clear results is disabled after an attack with results"
        assert export_btn.disabled is False, "Export CSV is disabled after an attack with results"

        markers_before = screen._template_editor(tab).content_widget.text.count("§")
        await pilot.click(clear_btn)
        await _settle(pilot, 120, until=lambda: table.row_count == 0)
        assert table.row_count == 0, f"table still has {table.row_count} rows after Clear"
        assert tab.result_count == 0, f"result_count after Clear: {tab.result_count}"
        assert clear_btn.disabled is True, "Clear results is still enabled after Clear"
        assert export_btn.disabled is True, "Export CSV is still enabled after Clear"
        assert not any("req" in str(counter) for counter in screen.header_spec().counters), (
            f"the header counter survived Clear: {screen.header_spec().counters!r}"
        )
        assert screen._template_editor(tab).content_widget.text.count("§") == markers_before, "Clear removed markers"
        assert app._exception is None


def test_result_count_is_derived_from_all_results() -> None:
    """_IntruderTabState.result_count is derived from all_results and read-only."""
    state = _IntruderTabState()
    assert state.result_count == 0, "a fresh tab state must report result_count 0"
    state.all_results.extend([object(), object(), object()])
    assert state.result_count == 3, f"result_count is not derived from all_results: {state.result_count}"
    state.all_results.clear()
    assert state.result_count == 0, "result_count did not follow the cleared results"
    with pytest.raises(AttributeError):
        state.result_count = 5


async def test_buttons_enable_while_rows_arrive() -> None:
    """Clear/Export become enabled as soon as the first rows arrive, before the attack ends."""
    reset_event_bus()
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, tab_id = await _open_intruder(pilot)
        tab = screen._active_tab
        assert tab is not None
        await _set_template(screen, pilot, tab_id, TEMPLATE)
        await _generate_numeric(app, pilot, screen, tab_id, 12)
        _install_client(screen, _FakeClient(delay=0.25))
        table = _table(screen, tab_id)
        clear_btn = screen.query_one(f"#btn-tab-clear-{tab_id}", ToolbarButton)
        export_btn = screen.query_one(f"#btn-tab-export-{tab_id}", ToolbarButton)

        await pilot.click(f"#btn-tab-start-{tab_id}")
        await _settle(pilot, 300, until=lambda: table.row_count >= 1)
        assert table.row_count >= 1, "no rows arrived during the attack"
        assert tab.running is True, "the attack finished before the mid-attack button check"
        assert tab.result_count >= 1, f"result_count is still {tab.result_count} while rows are visible"
        assert clear_btn.disabled is False, "Clear results stayed disabled while rows were arriving"
        assert export_btn.disabled is False, "Export CSV stayed disabled while rows were arriving"
        assert app._exception is None


# ══════════════════════════════════════════════════════════════════════════════
# D6 — payload dedupe (SPEC §9)
# ══════════════════════════════════════════════════════════════════════════════


def test_load_payloads_from_file_dedupes_first_seen_order(tmp_path) -> None:
    """load_payloads_from_file keeps unique payloads in first-seen order."""
    dup_file = tmp_path / "payloads.txt"
    dup_file.write_text("a\nb\nc\nd\ne\nf\ng\nh\na\n\n", encoding="utf-8")
    loaded = load_payloads_from_file(str(dup_file))
    assert loaded == ["a", "b", "c", "d", "e", "f", "g", "h"], f"duplicate or blank lines kept: {loaded!r}"

    comments_file = tmp_path / "comments.txt"
    comments_file.write_text("admin\n# comment\n\n  root  \ntest\n", encoding="utf-8")
    assert load_payloads_from_file(str(comments_file)) == ["admin", "root", "test"]
    assert load_payloads_from_file(str(tmp_path / "missing.txt")) == []


async def test_load_into_existing_set_skips_present_values(tmp_path) -> None:
    """Loading a file into an existing list adds only values not already present."""
    path = tmp_path / "set.txt"
    path.write_text("a\nb\nc\n", encoding="utf-8")
    tab = types.SimpleNamespace(
        tab_id="t-1",
        payload_sources=[["a"]],
        active_set_idx=0,
        payload_load_in_progress=False,
    )
    host = _PayloadHost(tab)
    sources = PayloadSources(host)
    await sources.load_eager(str(path), 0)
    assert list(tab.payload_sources[0]) == ["a", "b", "c"], f"merge appended duplicates: {tab.payload_sources[0]!r}"
    await sources.load_eager(str(path), 0)
    assert list(tab.payload_sources[0]) == ["a", "b", "c"], (
        f"loading the same file twice duplicated the set: {tab.payload_sources[0]!r}"
    )


def test_streamed_source_keeps_duplicates_by_design(tmp_path) -> None:
    """FilePayloadSource stays a verbatim line stream (duplicates kept by design)."""
    path = tmp_path / "streamed.txt"
    path.write_text("a\nb\na\n# comment\n\n", encoding="utf-8")
    source = FilePayloadSource(str(path))
    assert list(source) == ["a", "b", "a"], "the streamed source must keep duplicate lines verbatim"
    assert list(source) == ["a", "b", "a"], "re-iteration must keep the same verbatim order"
