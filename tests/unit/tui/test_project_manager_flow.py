"""Unit tests: tui/project_manager.py — project new/open/save/switch flows.

``PentoolApp`` is replaced by a small recording double: every Textual-level
call the manager makes (push_screen, notify, run_worker, require_module_screen,
module_screen, post_message) is captured, and dialogs/workers are completed by
invoking the captured callbacks directly — no real app launch or DB is needed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from textual.css.query import NoMatches

from pentool.core.events import SpiderFinished
from pentool.tui import project_manager as pm_module
from pentool.tui.messages import ProxyLoadProject
from pentool.tui.project_manager import ProjectManager
from pentool.tui.widgets.statusbar import StatusBar


class _FakeStatusBar:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bool]] = []

    def set_project(self, name: str, path: str, saved: bool) -> None:
        self.calls.append((name, path, saved))


class _FakeCfg:
    def __init__(self, db_path: str = "") -> None:
        self.db_path = db_path
        self.recent: list[str] = []
        self.recent_error: Exception | None = None

    def add_recent_project(self, path: str) -> None:
        if self.recent_error is not None:
            raise self.recent_error
        self.recent.append(path)


class _FakeProxy:
    def __init__(self, running: bool = True, scope: list[str] | None = None) -> None:
        self.is_running = running
        self.db_path = "old.db"
        self.scope = list(scope or [])
        self.match_replace_rules = ["rule"]
        self.cleared = 0
        self.enforce_calls: list[bool] = []
        self.set_scope_calls: list[list[str]] = []

    def clear_requests(self) -> None:
        self.cleared += 1

    def set_enforce_scope(self, value: bool) -> None:
        self.enforce_calls.append(value)

    def set_scope(self, scope: list[str]) -> None:
        self.set_scope_calls.append(list(scope))


class _FakeProxyService:
    def __init__(self, *, ready: bool = True, history: list[dict] | None = None) -> None:
        self.ready = ready
        self.history = history if history is not None else [{"id": 1}]
        self.switch_calls: list[str] = []
        self.switch_error: Exception | None = None

    def is_storage_ready(self) -> bool:
        return self.ready

    async def export_all_requests(self) -> list[dict]:
        return self.history

    async def switch_db(self, path: str) -> None:
        if self.switch_error is not None:
            raise self.switch_error
        self.switch_calls.append(path)


class _FakeDashboard:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.populated = 0
        self.activity: list[tuple[str, str]] = []

    def _populate_projects(self) -> None:
        self.populated += 1
        if self.error is not None:
            raise self.error

    def log_activity(self, message: str, level: str) -> None:
        self.activity.append((message, level))


class _FakeApp:
    """Recording double for the PentoolApp surface ProjectManager uses."""

    def __init__(self, **overrides: object) -> None:
        self._cfg = _FakeCfg()
        self._proxy: _FakeProxy | None = None
        self._proxy_api = MagicMock()
        self._proxy_service: _FakeProxyService | None = None
        self._project_path = ""
        self._project_loaded = True
        self._loop = None
        self.pushed: list[tuple[object, object]] = []
        self.notifies: list[tuple[str, dict]] = []
        self.workers: list[tuple[object, dict]] = []
        self.messages: list[object] = []
        self.stale: list[str] = []
        self.statusbar = _FakeStatusBar()
        self.__dict__["sub_title"] = ""
        self.screens: dict[str, object] = {}
        self.dashboards: dict[str, object] = {}
        self.statusbar_error: Exception | None = None
        self.sub_title_error: Exception | None = None
        self.stop_proxy_async = AsyncMock()
        self.load_custom_header = AsyncMock()
        self.load_host_limit = AsyncMock()
        self._stop_proxy_async = self.stop_proxy_async
        for key, value in overrides.items():
            setattr(self, key, value)

    # ProjectManager shortcuts read these attributes directly (properties on the app).
    def push_screen(self, screen: object, callback: object = None) -> None:
        self.pushed.append((screen, callback))

    def notify(self, message: str, **kwargs: object) -> None:
        self.notifies.append((message, kwargs))

    def run_worker(self, coro: object, **kwargs: object) -> None:
        self.workers.append((coro, kwargs))

    def query_one(self, widget_type: object):
        if widget_type is StatusBar:
            if self.statusbar_error is not None:
                raise self.statusbar_error
            return self.statusbar
        raise NoMatches("widget not mounted")

    def require_module_screen(self, module_id: str, cls: object) -> object:
        if module_id not in self.dashboards:
            raise NoMatches(f"no {module_id} screen")
        return self.dashboards[module_id]

    def module_screen(self, module_id: str) -> object | None:
        return self.screens.get(module_id)

    def mark_screen_stale(self, module_id: str) -> None:
        self.stale.append(module_id)

    def post_message(self, message: object) -> None:
        self.messages.append(message)


def _manager(app: _FakeApp | None = None) -> tuple[ProjectManager, _FakeApp]:
    fake = app if app is not None else _FakeApp()
    return ProjectManager(fake), fake  # type: ignore[arg-type]


def _last_callback(app: _FakeApp):
    return app.pushed[-1][1]


class TestNewProject:
    def test_none_path_does_nothing(self) -> None:
        pm, app = _manager()
        pm.new_project()
        assert len(app.pushed) == 1
        _last_callback(app)(None)
        assert app.workers == []

    def test_path_gets_db_suffix_and_switches_when_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pm, app = _manager()
        switch = MagicMock()
        monkeypatch.setattr(pm, "switch_project_db", switch)
        target = tmp_path / "fresh"

        pm.new_project()
        _last_callback(app)(str(target))

        switch.assert_called_once_with(str(target) + ".db", is_new=True)

    def test_existing_db_asks_to_confirm_overwrite(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        switch = MagicMock()
        monkeypatch.setattr(pm, "switch_project_db", switch)
        existing = tmp_path / "old.db"
        existing.write_bytes(b"")

        pm.new_project()
        _last_callback(app)(str(existing))

        assert len(app.pushed) == 2
        confirm_dialog, confirm_cb = app.pushed[-1]
        assert type(confirm_dialog).__name__ == "ConfirmDialog"
        switch.assert_not_called()

        confirm_cb(True)
        switch.assert_called_once_with(str(existing), is_new=True)

    def test_overwrite_cancel_returns_to_picker(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        switch = MagicMock()
        monkeypatch.setattr(pm, "switch_project_db", switch)
        existing = tmp_path / "old.db"
        existing.write_bytes(b"")

        pm.new_project()
        _last_callback(app)(str(existing))
        _last_callback(app)(False)

        assert len(app.pushed) == 3
        assert type(app.pushed[-1][0]).__name__ == "FileSelectorDialog"
        switch.assert_not_called()


class TestOpenProject:
    def test_start_dir_uses_current_project_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        app._project_path = str(tmp_path / "proj" / "a.db")
        pm, _ = _manager(app)
        pm.open_project()
        dialog = app.pushed[0][0]
        assert dialog._current_dir == tmp_path / "proj"

    def test_start_dir_falls_back_to_home(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        monkeypatch.setattr("os.path.expanduser", lambda path: "HOME")
        pm.open_project()
        dialog = app.pushed[0][0]
        assert dialog._current_dir == Path("HOME")

    def test_missing_file_reports_error(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        err = MagicMock()
        monkeypatch.setattr(pm_module, "_err", err)
        switch = MagicMock()
        monkeypatch.setattr(pm, "switch_project_db", switch)

        pm.open_project()
        _last_callback(app)(str(tmp_path / "nope.db"))
        _last_callback(app)(None)

        err.assert_called_once()
        assert err.call_args.args[1] == f"File not found: {tmp_path / 'nope.db'}"
        switch.assert_not_called()

    def test_existing_file_switches_project(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        switch = MagicMock()
        monkeypatch.setattr(pm, "switch_project_db", switch)
        db = tmp_path / "proj.db"
        db.write_bytes(b"")

        pm.open_project()
        _last_callback(app)(str(db))

        switch.assert_called_once_with(str(db), is_new=False)


class TestSaveProject:
    def test_save_copies_db_and_updates_dashboard(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        src = tmp_path / "live.db"
        src.write_bytes(b"sqlite-bytes")
        app = _FakeApp()
        app._cfg.db_path = str(src)
        dashboard = _FakeDashboard()
        app.dashboards["dashboard"] = dashboard
        pm, _ = _manager(app)
        monkeypatch.setattr(pm, "update_project_name", MagicMock())
        dest = tmp_path / "copy"

        pm.save_project()
        _last_callback(app)(None)
        _last_callback(app)(str(dest))

        saved = dest.with_name(dest.name + ".db")
        assert saved.read_bytes() == b"sqlite-bytes"
        assert app._project_path == str(saved)
        pm.update_project_name.assert_called_once_with(str(saved), saved=True)
        assert app.notifies[-1][0] == "Saved to copy.db"
        assert dashboard.populated == 1
        assert dashboard.activity[-1][1] == "ok"
        assert "saved to" in dashboard.activity[-1][0]

    def test_save_without_dashboard_still_succeeds(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        src = tmp_path / "live.db"
        src.write_bytes(b"x")
        app = _FakeApp()
        app._cfg.db_path = str(src)
        pm, _ = _manager(app)
        monkeypatch.setattr(pm, "update_project_name", MagicMock())

        pm.save_project()
        _last_callback(app)(str(tmp_path / "copy.db"))

        assert app.notifies[-1][0] == "Saved to copy.db"
        assert app._project_path == str(tmp_path / "copy.db")

    def test_save_failure_reports_error(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        app._cfg.db_path = str(tmp_path / "missing.db")
        pm, _ = _manager(app)
        err = MagicMock()
        monkeypatch.setattr(pm_module, "_err", err)

        pm.save_project()
        _last_callback(app)(str(tmp_path / "copy.db"))

        err.assert_called_once()
        assert err.call_args.args[1] == "Save failed"
        assert app._project_path == ""


class TestJsonDialogs:
    def test_save_json_adds_extension_and_delegates(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        do_save = MagicMock()
        monkeypatch.setattr(pm, "_do_save_json", do_save)

        pm.save_project_json()
        _last_callback(app)(None)
        _last_callback(app)(str(tmp_path / "export"))

        do_save.assert_called_once_with(str(tmp_path / "export") + ".json")

    def test_save_json_keeps_existing_extension(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        do_save = MagicMock()
        monkeypatch.setattr(pm, "_do_save_json", do_save)

        pm.save_project_json()
        _last_callback(app)(str(tmp_path / "export.json"))

        do_save.assert_called_once_with(str(tmp_path / "export.json"))

    def test_open_json_rejects_missing_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        err = MagicMock()
        monkeypatch.setattr(pm_module, "_err", err)
        do_load = MagicMock()
        monkeypatch.setattr(pm, "_do_load_json", do_load)

        pm.open_project_json()
        _last_callback(app)(None)
        _last_callback(app)(str(tmp_path / "missing.json"))

        err.assert_called_once()
        do_load.assert_not_called()

    def test_open_json_delegates_existing_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        do_load = MagicMock()
        monkeypatch.setattr(pm, "_do_load_json", do_load)
        data_file = tmp_path / "proj.json"
        data_file.write_text("{}", encoding="utf-8")

        pm.open_project_json()
        _last_callback(app)(str(data_file))

        do_load.assert_called_once_with(str(data_file))


class TestSaveJson:
    def test_do_save_json_collects_all_sections(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pytest.importorskip("pentool.tui.screens.scanner.screen")
        app = _FakeApp()
        app._proxy_api.export_project_data = MagicMock(return_value={"scope": ["a.com"]})
        app._proxy_service = _FakeProxyService(ready=True, history=[{"id": 1}, {"id": 2}])
        scanner = SimpleNamespace(get_scanner_export=MagicMock(return_value={"findings": [{"id": 1}]}))
        target = SimpleNamespace(project_export=MagicMock(return_value={"sitemap": {"a.com": []}}))
        intruder = SimpleNamespace(get_intruder_export=MagicMock(return_value={"results": ["r"]}))
        app.dashboards.update({"scanner": scanner, "target": target, "intruder": intruder})
        pm, _ = _manager(app)

        class _FakeFuture:
            def result(self, timeout: float | None = None) -> list[dict]:
                return [{"id": 1}, {"id": 2}]

        def fake_threadsafe(coro, loop):
            coro.close()
            return _FakeFuture()

        monkeypatch.setattr(pm_module.asyncio, "run_coroutine_threadsafe", fake_threadsafe)
        saved: dict[str, object] = {}
        save_project = MagicMock(side_effect=lambda path, data: saved.update({"path": path, "data": data}))
        monkeypatch.setattr("pentool.core.project.save_project", save_project)
        monkeypatch.setattr(pm, "update_project_name", MagicMock())
        monkeypatch.setattr(pm, "_collect_spider_sessions", MagicMock(return_value={"sessions": []}))

        out = tmp_path / "proj.json"
        pm._do_save_json(str(out))

        assert saved["path"] == str(out)
        data = saved["data"]
        assert data["scope"] == ["a.com"]
        assert data["http_history"] == [{"id": 1}, {"id": 2}]
        assert data["scanner"] == {"findings": [{"id": 1}]}
        assert data["target"] == {"sitemap": {"a.com": []}}
        assert data["intruder"] == {"results": ["r"]}
        assert data["spider"] == {"sessions": []}
        pm.update_project_name.assert_called_once_with(str(out))
        assert app.notifies[-1][0] == "Saved → proj.json"

    def test_do_save_json_falls_back_when_services_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = _FakeApp()
        app._proxy_api.export_project_data = MagicMock(return_value={"scope": []})
        app._proxy_service = None
        pm, _ = _manager(app)
        saved: dict[str, object] = {}
        monkeypatch.setattr(
            "pentool.core.project.save_project",
            MagicMock(side_effect=lambda path, data: saved.update({"data": data})),
        )
        monkeypatch.setattr(pm, "update_project_name", MagicMock())
        monkeypatch.setattr(pm, "_collect_spider_sessions", MagicMock(return_value={"sessions": []}))

        pm._do_save_json(str(tmp_path / "proj.json"))

        data = saved["data"]
        assert "http_history" not in data
        assert data["scanner"] == {"findings": []}
        assert data["target"] == {"sitemap": {}}
        assert data["intruder"] == {"results": []}

    def test_do_save_json_tolerates_history_and_screen_failures(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = _FakeApp()
        app._proxy_api.export_project_data = MagicMock(return_value={"scope": []})
        app._proxy_service = _FakeProxyService(ready=True)

        def broken_threadsafe(coro, loop):
            coro.close()
            raise RuntimeError("loop died")

        monkeypatch.setattr(pm_module.asyncio, "run_coroutine_threadsafe", broken_threadsafe)
        app.dashboards["target"] = SimpleNamespace(project_export=MagicMock(side_effect=RuntimeError("bad sitemap")))
        pm, _ = _manager(app)
        saved: dict[str, object] = {}
        monkeypatch.setattr(
            "pentool.core.project.save_project",
            MagicMock(side_effect=lambda path, data: saved.update({"data": data})),
        )
        monkeypatch.setattr(pm, "update_project_name", MagicMock())
        monkeypatch.setattr(pm, "_collect_spider_sessions", MagicMock(return_value={"sessions": []}))

        pm._do_save_json(str(tmp_path / "proj.json"))

        data = saved["data"]
        assert "http_history" not in data
        assert data["target"] == {"sitemap": {}}

    def test_do_save_json_reports_error_when_save_fails(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        app._proxy_api.export_project_data = MagicMock(side_effect=RuntimeError("export failed"))
        pm, _ = _manager(app)
        err = MagicMock()
        monkeypatch.setattr(pm_module, "_err", err)

        pm._do_save_json(str(tmp_path / "proj.json"))

        err.assert_called_once()
        assert err.call_args.args[1] == "Save failed"


class TestLoadJson:
    def test_load_error_reports_and_returns(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        monkeypatch.setattr("pentool.core.project.load_project", MagicMock(return_value=(None, "broken json")))
        err = MagicMock()
        monkeypatch.setattr(pm_module, "_err", err)
        import_data = MagicMock()
        app._proxy_api.import_project_data = import_data

        pm._do_load_json(str(tmp_path / "proj.json"))

        err.assert_called_once()
        assert "Load failed" in err.call_args.args[1]
        import_data.assert_not_called()

    def test_load_json_restores_sections_and_reports_counts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pytest.importorskip("pentool.tui.screens.scanner.screen")
        app = _FakeApp()
        app._proxy_api.import_project_data = MagicMock(return_value=(5, ""))
        scanner = SimpleNamespace(project_import=MagicMock(return_value=2))
        target = SimpleNamespace(project_import=MagicMock(return_value=3))
        intruder_api = SimpleNamespace(import_project_data=MagicMock(return_value=4))
        intruder = SimpleNamespace(_api=intruder_api)
        app.dashboards.update({"scanner": scanner, "target": target, "intruder": intruder})
        pm, _ = _manager(app)
        payload = {
            "scanner": {"findings": []},
            "target": {"sitemap": {}},
            "intruder": {"results": []},
        }
        monkeypatch.setattr("pentool.core.project.load_project", MagicMock(return_value=(payload, "")))
        monkeypatch.setattr(pm, "update_project_name", MagicMock())

        pm._do_load_json(str(tmp_path / "proj.json"))

        app._proxy_api.import_project_data.assert_called_once_with(payload)
        assert len(app.messages) == 1
        assert isinstance(app.messages[0], ProxyLoadProject)
        pm.update_project_name.assert_called_once_with(str(tmp_path / "proj.json"))
        message = app.notifies[-1][0]
        assert "proxy: 5, scanner: 2, target: 3, intruder: 4" in message

    def test_load_json_tolerates_section_failures(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        app._proxy_api.import_project_data = MagicMock(return_value=(1, "partial"))
        app.dashboards["target"] = SimpleNamespace(project_import=MagicMock(side_effect=RuntimeError("bad sitemap")))
        app.dashboards["intruder"] = SimpleNamespace(_api=None)
        pm, _ = _manager(app)
        monkeypatch.setattr("pentool.core.project.load_project", MagicMock(return_value=({}, "")))
        monkeypatch.setattr(pm, "update_project_name", MagicMock())

        pm._do_load_json(str(tmp_path / "proj.json"))

        message = app.notifies[-1][0]
        assert "proxy: 1, scanner: 0, target: 0, intruder: 0" in message

    def test_load_json_reports_error_when_post_message_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = _FakeApp()
        app._proxy_api.import_project_data = MagicMock(return_value=(0, ""))
        app.post_message = MagicMock(side_effect=RuntimeError("no loop"))
        pm, _ = _manager(app)
        monkeypatch.setattr("pentool.core.project.load_project", MagicMock(return_value=({}, "")))
        err = MagicMock()
        monkeypatch.setattr(pm_module, "_err", err)

        pm._do_load_json(str(tmp_path / "proj.json"))

        err.assert_called_once()
        assert err.call_args.args[1] == "Load failed"


class TestSwitchProject:
    def test_switch_project_db_schedules_worker(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        pm._prepare_switch = MagicMock()
        do_switch = AsyncMock()
        pm._do_switch = do_switch
        path = str(tmp_path / "p.db")

        pm.switch_project_db(path, is_new=True)

        pm._prepare_switch.assert_called_once_with(path, True)
        assert len(app.workers) == 1
        coro, kwargs = app.workers[0]
        assert kwargs == {"exclusive": True, "thread": False}
        coro.close()
        do_switch.assert_called_once_with(path, True)

    @pytest.mark.asyncio
    async def test_switch_project_db_awaited_runs_prepare_and_switch(self, tmp_path: Path) -> None:
        pm, app = _manager()
        order: list[str] = []
        pm._prepare_switch = MagicMock(side_effect=lambda path, is_new: order.append("prepare"))
        pm._do_switch = AsyncMock(side_effect=lambda path, is_new: order.append("switch"))
        path = str(tmp_path / "p.db")

        await pm.switch_project_db_awaited(path, is_new=False)

        assert order == ["prepare", "switch"]
        pm._do_switch.assert_awaited_once_with(path, False)


class TestPrepareSwitch:
    def test_prepare_switch_sets_state_and_notifies(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        proxy = _FakeProxy(running=True)
        app = _FakeApp()
        app._proxy = proxy
        app._project_loaded = True
        dashboard = _FakeDashboard()
        app.dashboards["dashboard"] = dashboard
        pm, _ = _manager(app)
        monkeypatch.setattr(pm, "update_project_name", MagicMock())
        new_dir = tmp_path / "nested" / "proj"
        path = str(new_dir / "p.db")

        pm._prepare_switch(path, is_new=True)

        assert (new_dir).is_dir()
        assert app._project_loaded is False
        assert app._cfg.db_path == path
        assert app._project_path == path
        assert proxy.db_path == path
        assert proxy.cleared == 1
        assert proxy.scope == []
        assert proxy.match_replace_rules == []
        assert proxy.enforce_calls == [False]
        assert app.notifies[0][0] == "Proxy stopped to switch project"
        assert app.notifies[0][1]["severity"] == "warning"
        assert app.notifies[-1] == ("Created: p.db", {"severity": "success"})
        assert dashboard.populated == 1
        assert dashboard.activity[-1][1] == "ok"
        assert "created from" in dashboard.activity[-1][0]

    def test_prepare_switch_open_project_uses_information_severity(self, tmp_path: Path) -> None:
        pm, app = _manager()
        pm.update_project_name = MagicMock()  # type: ignore[method-assign]
        proxy = _FakeProxy(running=False)
        app._proxy = proxy

        pm._prepare_switch(str(tmp_path / "existing.db"), is_new=False)

        assert proxy.cleared == 0
        assert proxy.enforce_calls == []
        assert app.notifies[-1] == ("Opened: existing.db", {"severity": "information"})

    def test_prepare_switch_tolerates_proxy_reset_failure(self, tmp_path: Path) -> None:
        class _BrokenProxy(_FakeProxy):
            def clear_requests(self) -> None:
                raise RuntimeError("proxy wedged")

        app = _FakeApp()
        app._proxy = _BrokenProxy(running=False)
        pm, _ = _manager(app)
        pm.update_project_name = MagicMock()  # type: ignore[method-assign]

        pm._prepare_switch(str(tmp_path / "p.db"), is_new=True)

        assert app.notifies[-1][0] == "Created: p.db"

    def test_prepare_switch_without_dashboard_is_quiet(self, tmp_path: Path) -> None:
        pm, app = _manager()
        pm.update_project_name = MagicMock()  # type: ignore[method-assign]

        pm._prepare_switch(str(tmp_path / "p.db"), is_new=False)

        assert app._cfg.db_path == str(tmp_path / "p.db")

    def test_prepare_switch_dashboard_error_is_logged(self, tmp_path: Path) -> None:
        app = _FakeApp()
        app.dashboards["dashboard"] = _FakeDashboard(error=RuntimeError("dashboard broken"))
        pm, _ = _manager(app)
        pm.update_project_name = MagicMock()  # type: ignore[method-assign]

        pm._prepare_switch(str(tmp_path / "p.db"), is_new=True)

        assert app.notifies[-1][0] == "Created: p.db"


class TestDoSwitch:
    @pytest.mark.asyncio
    async def test_do_switch_new_project_clears_proxy_view(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        proxy_screen = SimpleNamespace(clear_view=AsyncMock())
        app.screens["proxy"] = proxy_screen
        app._proxy_service = _FakeProxyService()
        pm, _ = _manager(app)
        monkeypatch.setattr(pm_module, "init_project_db", AsyncMock())
        reload_screens = AsyncMock()
        monkeypatch.setattr(pm, "_reload_project_screens", reload_screens)

        await pm._do_switch("new.db", is_new=True)

        assert pm._current_path == "new.db"
        assert pm._current_is_new is True
        app.stop_proxy_async.assert_awaited_once()
        app.load_custom_header.assert_awaited_once()
        app.load_host_limit.assert_awaited_once()
        assert app._proxy_service.switch_calls == ["new.db"]
        proxy_screen.clear_view.assert_awaited_once()
        assert app._project_loaded is True
        reload_screens.assert_awaited_once_with("new.db", is_new=True)

    @pytest.mark.asyncio
    async def test_do_switch_open_project_skips_view_clear(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        app._proxy_service = None
        pm, _ = _manager(app)
        monkeypatch.setattr(pm_module, "init_project_db", AsyncMock())
        monkeypatch.setattr(pm, "_reload_project_screens", AsyncMock())
        clear = AsyncMock()
        app.screens["proxy"] = SimpleNamespace(clear_view=clear)

        await pm._do_switch("old.db", is_new=False)

        assert clear.await_count == 0
        assert app._project_loaded is True

    @pytest.mark.asyncio
    async def test_do_switch_new_project_without_proxy_screen(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        pm, _ = _manager(app)
        monkeypatch.setattr(pm_module, "init_project_db", AsyncMock())
        monkeypatch.setattr(pm, "_reload_project_screens", AsyncMock())

        await pm._do_switch("new.db", is_new=True)

        assert app._project_loaded is True

    @pytest.mark.asyncio
    async def test_do_switch_clear_view_error_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        app.screens["proxy"] = SimpleNamespace(clear_view=AsyncMock(side_effect=RuntimeError("table gone")))
        pm, _ = _manager(app)
        monkeypatch.setattr(pm_module, "init_project_db", AsyncMock())
        monkeypatch.setattr(pm, "_reload_project_screens", AsyncMock())

        await pm._do_switch("new.db", is_new=True)

        assert app._project_loaded is True

    @pytest.mark.asyncio
    async def test_init_new_db_failure_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, _ = _manager()
        monkeypatch.setattr(pm_module, "init_project_db", AsyncMock(side_effect=RuntimeError("disk full")))
        log = MagicMock()
        monkeypatch.setattr(pm_module, "logger", log)

        await pm._init_new_db("x.db")

        assert "disk full" in str(log.warning.call_args)
        assert log.warning.call_args.args[0] == "_init_new_db: %s"


class TestReloadScreens:
    @pytest.mark.asyncio
    async def test_reload_project_screens_reloads_mounted_and_marks_rest_stale(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = _FakeApp()
        proxy_screen = object()
        target_screen = object()
        app.screens = {"proxy": proxy_screen, "target": target_screen}
        pm, _ = _manager(app)
        monkeypatch.setattr(pm_module, "_RELOADABLE_MODULES", ("proxy", "target", "scanner"))
        reload_screen = AsyncMock()
        monkeypatch.setattr(pm, "reload_screen", reload_screen)

        await pm._reload_project_screens("p.db", is_new=True)

        assert app.stale == ["scanner"]
        reloaded = sorted(call.args[0] for call in reload_screen.await_args_list)
        assert reloaded == ["proxy", "target"]

    @pytest.mark.asyncio
    async def test_reload_project_screens_isolates_reload_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _FakeApp()
        app.screens = {"proxy": object(), "target": object()}
        pm, _ = _manager(app)
        monkeypatch.setattr(pm_module, "_RELOADABLE_MODULES", ("proxy", "target"))
        attempted: list[str] = []

        async def fake_reload(module_id: str, screen: object) -> None:
            attempted.append(module_id)
            if module_id == "proxy":
                raise RuntimeError("proxy reload failed")

        monkeypatch.setattr(pm, "reload_screen", fake_reload)

        await pm._reload_project_screens("p.db", is_new=False)

        assert sorted(attempted) == ["proxy", "target"]

    @pytest.mark.asyncio
    async def test_reload_project_screens_with_nothing_mounted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, app = _manager()
        monkeypatch.setattr(pm_module, "_RELOADABLE_MODULES", ("proxy", "target"))

        await pm._reload_project_screens("p.db", is_new=True)

        assert app.stale == ["proxy", "target"]


class TestReloadScreen:
    @pytest.mark.asyncio
    async def test_new_project_prefers_reset_over_reload(self) -> None:
        pm, _ = _manager()
        calls: list[str] = []

        class _Screen:
            async def reset_for_new_project(self) -> None:
                calls.append("reset")

            async def reload_from_project(self, path: str) -> None:
                calls.append(f"reload:{path}")

        await pm.reload_screen("target", _Screen(), is_new=True)

        assert calls == ["reset"]

    @pytest.mark.asyncio
    async def test_open_project_calls_reload_with_path(self) -> None:
        pm, _ = _manager()
        pm._current_path = "opened.db"
        calls: list[str] = []

        class _Screen:
            async def reset_for_new_project(self) -> None:
                calls.append("reset")

            async def reload_from_project(self, path: str) -> None:
                calls.append(f"reload:{path}")

        await pm.reload_screen("target", _Screen(), is_new=False)

        assert calls == ["reload:opened.db"]

    @pytest.mark.asyncio
    async def test_none_is_new_uses_last_switch(self) -> None:
        pm, _ = _manager()
        pm._current_path = "last.db"
        pm._current_is_new = True
        calls: list[str] = []

        class _Screen:
            async def reset_for_new_project(self) -> None:
                calls.append("reset")

        await pm.reload_screen("target", _Screen(), is_new=None)

        assert calls == ["reset"]

    @pytest.mark.asyncio
    async def test_screen_with_only_reload(self) -> None:
        pm, _ = _manager()
        pm._current_path = "p.db"
        calls: list[str] = []

        class _Screen:
            async def reload_from_project(self, path: str) -> None:
                calls.append(path)

        await pm.reload_screen("proxy", _Screen(), is_new=True)

        assert calls == ["p.db"]

    @pytest.mark.asyncio
    async def test_screen_with_only_reset_on_open(self) -> None:
        pm, _ = _manager()
        calls: list[str] = []

        class _Screen:
            async def reset_for_new_project(self) -> None:
                calls.append("reset")

        await pm.reload_screen("proxy", _Screen(), is_new=False)

        assert calls == ["reset"]

    @pytest.mark.asyncio
    async def test_screen_without_contract_is_noop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, _ = _manager()
        log = MagicMock()
        monkeypatch.setattr(pm_module, "logger", log)

        await pm.reload_screen("proxy", SimpleNamespace(), is_new=False)

        assert "nothing to reload" in log.debug.call_args.args[0]

    @pytest.mark.asyncio
    async def test_scanner_skips_when_pro_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, _ = _manager()
        monkeypatch.setattr("pentool.tui.screens.SCANNER_SCREEN_AVAILABLE", False)
        screen = SimpleNamespace(reset_for_new_project=AsyncMock(), reload_from_project=AsyncMock())

        await pm.reload_screen("scanner", screen, is_new=False)

        screen.reset_for_new_project.assert_not_awaited()
        screen.reload_from_project.assert_not_awaited()


class TestSpiderSessionsAndName:
    def test_collect_spider_sessions_maps_history(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, _ = _manager()
        event = SimpleNamespace(
            base_url="https://example.com", pages_count=3, forms_count=1, endpoints_count=7, timestamp=99
        )
        bus = MagicMock()
        bus.get_history.return_value = [event]
        monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)

        result = pm._collect_spider_sessions()

        assert result == {
            "sessions": [
                {
                    "base_url": "https://example.com",
                    "pages_count": 3,
                    "forms_count": 1,
                    "endpoints_count": 7,
                    "timestamp": 99,
                }
            ]
        }
        assert bus.get_history.call_args.kwargs == {"event_type": SpiderFinished, "limit": 100}

    def test_collect_spider_sessions_tolerates_history_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, _ = _manager()
        bus = MagicMock()
        bus.get_history.side_effect = RuntimeError("history broken")
        monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)

        assert pm._collect_spider_sessions() == {"sessions": []}

    def test_update_project_name_strips_db_and_records_recent(self) -> None:
        pm, app = _manager()

        pm.update_project_name("/work/demo.db", saved=False)

        assert app.statusbar.calls == [("demo", "/work/demo.db", False)]
        assert app.sub_title == "project: demo"
        assert app._cfg.recent == ["/work/demo.db"]

    def test_update_project_name_empty_path_uses_placeholder(self) -> None:
        pm, app = _manager()

        pm.update_project_name("", saved=True)

        assert app.statusbar.calls == [("new project", "", True)]
        assert app.sub_title == "project: new project"
        assert app._cfg.recent == []

    def test_update_project_name_survives_statusbar_and_recent_errors(self) -> None:
        app = _FakeApp()
        app.statusbar_error = NoMatches("bar missing")
        app._cfg.recent_error = RuntimeError("config read-only")
        pm, _ = _manager(app)

        pm.update_project_name("proj.db", saved=True)

        assert app.sub_title == "project: proj"
        assert app.statusbar.calls == []
        assert app._cfg.recent == []

    def test_update_project_name_ignores_title_setter_error(self) -> None:
        class _BoomApp(_FakeApp):
            @property
            def sub_title(self) -> str:
                return ""

            @sub_title.setter
            def sub_title(self, value: str) -> None:
                raise RuntimeError("title locked")

        app = _BoomApp()
        pm = ProjectManager(app)  # type: ignore[arg-type]

        pm.update_project_name("proj.db", saved=True)

        assert app.statusbar.calls == [("proj", "proj.db", True)]
        assert app._cfg.recent == ["proj.db"]


class TestShortcutProperties:
    def test_properties_delegate_to_app(self) -> None:
        app = _FakeApp()
        cfg = app._cfg
        proxy = _FakeProxy()
        service = _FakeProxyService()
        app._proxy = proxy
        app._proxy_service = service
        pm, _ = _manager(app)

        assert pm._cfg is cfg
        assert pm._proxy is proxy
        assert pm._proxy_api is app._proxy_api
        assert pm._proxy_service is service

    def test_collect_spider_sessions_returns_dict_even_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pm, _ = _manager()
        bus = MagicMock()
        bus.get_history.return_value = []
        monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)

        assert pm._collect_spider_sessions() == {"sessions": []}
