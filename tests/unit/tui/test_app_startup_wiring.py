"""Unit tests for the app startup / URL-seeding module (ARCH-APP-2).

Drives `app_startup` through fake host objects (no Textual app): startup
wiring, pending history rows, `--url` seeding/browser fetch, update checks,
target paths, helpers and the thin delegates kept on `PentoolApp`.
"""

from __future__ import annotations

import asyncio
import inspect
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import InvalidThemeError

from pentool.core.events import (
    FindingDiscovered,
    PassiveScanToggled,
    ProxyRequestCaptured,
    ProxyRequestCompleted,
    ReconDiscovered,
    ScanFinished,
    ScanProgressEvent,
    ScanStarted,
)
from pentool.tui import app_startup
from pentool.tui.app import PentoolApp
from pentool.tui.messages import SendUrlToTarget


class _Bus:
    def __init__(self) -> None:
        self.subscriptions: list[tuple[type, object]] = []

    def subscribe(self, event: type, handler: object) -> None:
        self.subscriptions.append((event, handler))


class _Cfg:
    def __init__(self, **overrides: object) -> None:
        self.log_file = "app.log"
        self.log_level = "INFO"
        self.proxy_host = "127.0.0.1"
        self.proxy_port = 8080
        self.cert_dir = "certs"
        self.db_path = "pentool.db"
        self.intercept_enabled = True
        self.scope = ["scope.example"]
        self.check_updates = True
        self.theme = "textual-dark"
        self.recent_projects: list[str] = []
        self.projects_dir = "projects"
        self.ai_enabled = False
        self.observers: list[object] = []
        for key, value in overrides.items():
            setattr(self, key, value)

    def add_observer(self, callback: object) -> None:
        self.observers.append(callback)


class _FakeApp:
    def __init__(self, *, engine: str = "daemon", **cfg_overrides: object) -> None:
        self._cfg = _Cfg(**cfg_overrides)
        self._proxy_engine = engine
        self._proxy = SimpleNamespace(is_running=True, host="127.0.0.1", port=8080)
        self._proxy_service = SimpleNamespace(init_storage=self._init_storage)
        self._proxy_api = SimpleNamespace(create_proxy=self._create_proxy, set_proxy=self._set_proxy)
        self._pending_start_urls: list[str] | None = None
        self._pending_open_last = False
        self._pending_start_browser = False
        self._pending_start_plain_http = False
        self._pending_start_ai = False
        self._hints_module = ""
        self.calls: list[tuple] = []
        self.workers: list[tuple[str, dict]] = []
        self.after_refresh: list[tuple] = []
        self.notices: list[tuple] = []
        if not isinstance(getattr(type(self), "theme", None), property):
            self.theme = "textual-dark"
        self.created_proxy = None
        self.proxy_injected = None
        self._init_storage_error: Exception | None = None
        self._init_storage_calls = 0
        self._custom_header_calls = 0
        self._host_limit_calls = 0

    async def _init_storage(self) -> None:
        self._init_storage_calls += 1
        if self._init_storage_error is not None:
            raise self._init_storage_error

    def _create_proxy(self, **kwargs: object):  # noqa: ANN202
        self.created_proxy = kwargs
        return self._proxy

    def _set_proxy(self, proxy: object) -> None:
        self.proxy_injected = proxy

    def _guard_forward_event(self) -> None:
        self.calls.append(("guard",))

    def _render_hints(self) -> None:
        self.calls.append(("render_hints",))

    def _refresh_header(self) -> None:
        self.calls.append(("refresh_header",))

    def call_after_refresh(self, callback, *args) -> None:  # noqa: ANN001
        self.after_refresh.append((callback, args))

    def run_worker(self, coro, **kwargs) -> None:  # noqa: ANN001, ANN003
        self.workers.append((coro.cr_code.co_name, kwargs))
        if inspect.iscoroutine(coro):
            coro.close()

    async def load_custom_header(self) -> None:
        self._custom_header_calls += 1

    async def load_host_limit(self) -> None:
        self._host_limit_calls += 1

    def _update_status(self) -> None:
        self.calls.append(("update_status",))

    def _subscribe_bus_handlers(self) -> None:
        self.calls.append(("subscribe",))

    def notify(self, message: str, **kwargs) -> None:  # noqa: ANN003
        self.notices.append((message, kwargs))

    def apply_terminal_opacity_on_start(self) -> None:
        self.calls.append(("opacity",))

    def _setup_signal_handlers(self) -> None:
        self.calls.append(("signals",))

    def _cfg_observer_cb(self, changed: dict) -> None:  # noqa: ANN001
        self.calls.append(("cfg_observer", changed))

    def _setup_auto_save(self) -> None:
        self.calls.append(("autosave",))

    def _refresh_tab_locks(self) -> None:
        self.calls.append(("tab_locks",))

    def _start_ai_if_enabled(self) -> None:
        self.calls.append(("ai",))

    async def _prewarm_ca(self) -> None:
        return None

    async def _seed_pending_urls(self, urls: list[str]) -> None:
        return None

    async def _auto_open_last_project(self) -> None:
        return None

    async def _check_for_updates(self) -> None:
        return None

    async def _check_for_pro_update(self) -> None:
        return None

    def _freeze_gc_after_startup(self) -> None:
        self.calls.append(("freeze",))

    def _on_bus_finding_discovered(self, event) -> None:  # noqa: ANN001
        self.calls.append(("finding", event))

    def _on_bus_scan_started(self, event) -> None:  # noqa: ANN001
        self.calls.append(("scan_started", event))

    def _on_bus_scan_finished(self, event) -> None:  # noqa: ANN001
        self.calls.append(("scan_finished", event))

    def _on_bus_scan_progress(self, event) -> None:  # noqa: ANN001
        self.calls.append(("scan_progress", event))

    def _on_bus_passive_toggled(self, event) -> None:  # noqa: ANN001
        self.calls.append(("passive", event))

    def _on_bus_proxy_captured(self, event) -> None:  # noqa: ANN001
        self.calls.append(("proxy_captured", event))

    def _on_bus_proxy_completed(self, event) -> None:  # noqa: ANN001
        self.calls.append(("proxy_completed", event))

    def _on_bus_recon_discovered(self, event) -> None:  # noqa: ANN001
        self.calls.append(("recon", event))


# ── on_mount startup wiring ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_on_mount_daemon_startup_wires_everything(monkeypatch) -> None:
    app = _FakeApp(scope=["scope.example"], check_updates=True)
    marks: list[str] = []
    logged: list[tuple] = []
    faulthandler_calls: list[str] = []
    pyarrow_calls: list[str] = []
    clients: list[dict] = []
    dbs: list[str] = []

    async def _init_db(path: str) -> None:
        dbs.append(path)

    class _FakeProxyClient:
        def __init__(self, **kwargs: object) -> None:
            clients.append(kwargs)
            self.intercept_enabled = False
            self.scope: list[str] = []

    monkeypatch.delenv("PENTOOL_COORDS_FILE", raising=False)
    monkeypatch.setattr(app_startup, "setup_logging", lambda path, level: logged.append((path, level)))
    monkeypatch.setattr(app_startup, "_setup_faulthandler", lambda path: faulthandler_calls.append(path))
    monkeypatch.setattr(app_startup, "init_project_db", _init_db)
    monkeypatch.setattr(app_startup, "ProxyClient", _FakeProxyClient)
    monkeypatch.setattr(app_startup, "_release_pyarrow_thread", lambda: pyarrow_calls.append("release"))
    monkeypatch.setattr("pentool._startup_clock.mark", marks.append)
    monkeypatch.setattr("pentool.utils.terminal_check.get_terminal_warning", lambda: "terminal warning")

    await app_startup.on_mount(app)

    assert logged == [("app.log", "INFO")]
    assert faulthandler_calls == ["app.log"]
    assert ("guard",) in app.calls and ("render_hints",) in app.calls and ("refresh_header",) in app.calls
    assert ("subscribe",) in app.calls
    assert app._hints_module == "dashboard"
    assert dbs == ["pentool.db"]
    assert clients == [
        {
            "host": "127.0.0.1",
            "port": 8080,
            "cert_dir": "certs",
            "db_path": "pentool.db",
        }
    ]
    assert app._proxy.intercept_enabled is True
    assert app._proxy.scope == ["scope.example"]
    assert app.proxy_injected is app._proxy
    assert app._init_storage_calls == 1
    assert app._custom_header_calls == 1 and app._host_limit_calls == 1
    assert pyarrow_calls == ["release"]
    assert ("terminal warning", {"severity": "warning", "timeout": 6}) in app.notices
    assert ("opacity",) in app.calls and ("signals",) in app.calls and ("autosave",) in app.calls
    assert ("tab_locks",) in app.calls and ("ai",) in app.calls
    assert app._cfg.observers == [app._cfg_observer_cb]
    assert app.theme == "textual-dark"
    assert [name for name, _kw in app.workers] == ["_prewarm_ca", "_check_for_updates", "_check_for_pro_update"]
    assert all(kw == {"exclusive": False, "thread": False} for _name, kw in app.workers)
    assert marks[:3] == ["on_mount begin", "project db ready", "proxy storage ready"]
    assert marks[-1] == "on_mount end (workers scheduled)"
    callbacks = [cb for cb, _args in app.after_refresh]
    assert app._freeze_gc_after_startup in callbacks


@pytest.mark.asyncio
async def test_on_mount_embedded_proxy_and_pending_open_last(monkeypatch) -> None:
    app = _FakeApp(engine="embedded", check_updates=False)
    app._pending_open_last = True
    monkeypatch.delenv("PENTOOL_COORDS_FILE", raising=False)
    monkeypatch.setattr(app_startup, "setup_logging", lambda *a: None)
    monkeypatch.setattr(app_startup, "_setup_faulthandler", lambda *a: None)
    monkeypatch.setattr(app_startup, "init_project_db", lambda path: _noop())
    monkeypatch.setattr(app_startup, "_release_pyarrow_thread", lambda: None)
    monkeypatch.setattr("pentool._startup_clock.mark", lambda name: None)
    monkeypatch.setattr("pentool.utils.terminal_check.get_terminal_warning", lambda: None)

    await app_startup.on_mount(app)

    assert app.created_proxy == {
        "host": "127.0.0.1",
        "port": 8080,
        "cert_dir": "certs",
        "db_path": "pentool.db",
    }
    assert app.proxy_injected is app._proxy
    assert [name for name, _kw in app.workers] == ["_prewarm_ca", "_auto_open_last_project", "_check_for_pro_update"]


async def _noop() -> None:
    return None


@pytest.mark.asyncio
async def test_on_mount_survives_db_storage_and_theme_failures(monkeypatch) -> None:
    exceptions: list[tuple] = []
    debugs: list[tuple] = []

    async def _failing_db(_path: str) -> None:
        raise RuntimeError("db broken")

    class _BadThemeApp(_FakeApp):
        @property
        def theme(self):  # noqa: ANN202
            return ""

        @theme.setter
        def theme(self, value: str) -> None:
            raise InvalidThemeError(value)

    bad = _BadThemeApp(check_updates=False)
    bad._init_storage_error = RuntimeError("storage broken")

    monkeypatch.delenv("PENTOOL_COORDS_FILE", raising=False)
    monkeypatch.setattr(app_startup, "setup_logging", lambda *a: None)
    monkeypatch.setattr(app_startup, "_setup_faulthandler", lambda *a: None)
    monkeypatch.setattr(app_startup, "init_project_db", _failing_db)
    monkeypatch.setattr(app_startup, "_release_pyarrow_thread", lambda: None)
    monkeypatch.setattr("pentool._startup_clock.mark", lambda name: None)
    monkeypatch.setattr("pentool.utils.terminal_check.get_terminal_warning", lambda: None)
    monkeypatch.setattr(app_startup.logger, "exception", lambda msg, *a, **k: exceptions.append((msg, a)))
    monkeypatch.setattr(app_startup.logger, "debug", lambda msg, *a, **k: debugs.append((msg, a)))

    await app_startup.on_mount(bad)

    assert any("DB init failed" in str(msg) for msg, _a in exceptions)
    assert any("ProxyService.init_storage failed" in str(msg) for msg, _a in exceptions)
    assert any("saved theme" in str(msg) for msg, _a in debugs)
    assert bad._init_storage_calls == 1


@pytest.mark.asyncio
async def test_on_mount_pending_urls_schedules_seed_worker(monkeypatch) -> None:
    app = _FakeApp(check_updates=False)
    app._pending_start_urls = ["https://a.example/"]
    monkeypatch.delenv("PENTOOL_COORDS_FILE", raising=False)
    monkeypatch.setattr(app_startup, "setup_logging", lambda *a: None)
    monkeypatch.setattr(app_startup, "_setup_faulthandler", lambda *a: None)
    monkeypatch.setattr(app_startup, "init_project_db", lambda path: _noop())
    monkeypatch.setattr(app_startup, "_release_pyarrow_thread", lambda: None)
    monkeypatch.setattr("pentool._startup_clock.mark", lambda name: None)
    monkeypatch.setattr("pentool.utils.terminal_check.get_terminal_warning", lambda: None)

    await app_startup.on_mount(app)

    assert [name for name, _kw in app.workers] == ["_prewarm_ca", "_seed_pending_urls", "_check_for_pro_update"]


# ── pending history rows ─────────────────────────────────────────────────────


class _HistoryService:
    def __init__(self) -> None:
        self.stored: list = []
        self.deleted: list[int] = []
        self.fail_urls: set[str] = set()
        self.fail_delete: set[int] = set()
        self.next_id = 1

    async def store_request(self, entry):  # noqa: ANN001, ANN202
        if entry.url in self.fail_urls:
            raise RuntimeError("insert failed")
        self.stored.append(entry)
        row_id = self.next_id
        self.next_id += 1
        return row_id

    async def delete_request(self, row_id: int) -> None:
        if row_id in self.fail_delete:
            raise RuntimeError("delete failed")
        self.deleted.append(row_id)


@pytest.mark.asyncio
async def test_pending_history_rows_store_and_finalize_with_error_isolation(monkeypatch) -> None:
    service = _HistoryService()
    app = SimpleNamespace(_proxy_service=service)
    warnings: list[tuple] = []
    debug: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "warning", lambda msg, *a, **k: warnings.append((msg, a)))
    monkeypatch.setattr(app_startup.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))

    rows = await app_startup._store_pending_history_rows(app, ["example.com", "https://other.test/x"])
    assert rows == [1, 2]
    assert [entry.url for entry in service.stored] == ["https://example.com", "https://other.test/x"]
    assert all(entry.id.startswith("pending-") for entry in service.stored)
    assert all(entry.state == "forwarded" and entry.response is None for entry in service.stored)

    service.fail_urls.add("https://bad.test")
    assert await app_startup._store_pending_history_rows(app, ["https://bad.test"]) == []
    assert warnings and "pending history row not stored" in str(warnings[0][0])

    service.fail_delete.add(2)
    await app_startup._finalize_pending_history_rows(app, [1, 2, 3])
    assert service.deleted == [1, 3]
    assert debug and "placeholder row" in str(debug[0][0])

    assert await app_startup._store_pending_history_rows(SimpleNamespace(_proxy_service=None), ["x"]) == []
    await app_startup._finalize_pending_history_rows(SimpleNamespace(_proxy_service=None), [1])
    await app_startup._finalize_pending_history_rows(app, [])


@pytest.mark.asyncio
async def test_auto_open_last_project_opens_existing_recent(monkeypatch, tmp_path) -> None:
    async def _no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(app_startup, "asyncio", SimpleNamespace(sleep=_no_sleep))
    switched: list[tuple] = []
    pm = SimpleNamespace(switch_project_db=lambda path, is_new=False: switched.append((path, is_new)))
    app = SimpleNamespace(_cfg=SimpleNamespace(recent_projects=[]), _pm=pm)
    await app_startup._auto_open_last_project(app)
    assert switched == []

    app._cfg.recent_projects = [str(tmp_path / "missing.db")]
    await app_startup._auto_open_last_project(app)
    assert switched == []

    existing = tmp_path / "existing.db"
    existing.write_text("", encoding="utf-8")
    app._cfg.recent_projects = [str(existing)]
    await app_startup._auto_open_last_project(app)
    assert switched == [(str(existing), False)]


# ── --url seeding ────────────────────────────────────────────────────────────


class _SeedApp:
    def __init__(self, *, browser: bool = True, ai: bool = False, fail_switch: bool = False) -> None:
        self._cfg = SimpleNamespace(cert_dir="/certs")
        self._pm = SimpleNamespace(switch_project_db_awaited=self._switch)
        self._proxy = SimpleNamespace(is_running=False, host="127.0.0.1", port=8080)
        self._pending_start_browser = browser
        self._pending_start_plain_http = False
        self._pending_start_ai = ai
        self.fail_switch = fail_switch
        self.events: list[tuple] = []
        self.posted: list = []
        self.after_refresh: list = []
        self.notices: list[tuple] = []
        self.workers: list[str] = []
        self.ensured: list[str] = []
        self.pending_rows = [10, 11]
        self.fetch_ok = True
        self.fetch_error: Exception | None = None
        self.ensure_error: Exception | None = None
        self.start_error: Exception | None = None
        self.browser_calls: list[list[str]] = []
        self.fallback_calls: list[tuple] = []

    async def _switch(self, path: str, is_new: bool = False) -> None:
        self.events.append(("switch", path, is_new))
        if self.fail_switch:
            raise OSError("cannot create")

    def _project_path_for_target(self, url: str) -> str:
        self.events.append(("path", url))
        return "/tmp/seed.db"

    async def ensure_module_screen(self, module_id: str, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        self.events.append(("ensure", module_id))
        if self.ensure_error is not None:
            raise self.ensure_error
        self.ensured.append(module_id)

    def post_message(self, msg) -> None:  # noqa: ANN001
        self.events.append(("post", type(msg).__name__))
        self.posted.append(msg)

    def _start_proxy(self, *, notify: bool = True) -> None:  # noqa: ARG002
        self.events.append(("start_proxy",))
        if self.start_error is not None:
            raise self.start_error

    async def _store_pending_history_rows(self, urls: list[str]) -> list[int]:
        self.events.append(("pending", tuple(urls)))
        return self.pending_rows

    async def _finalize_pending_history_rows(self, rows: list[int]) -> None:
        self.events.append(("finalize", tuple(rows)))

    def _do_browser_fetch_sync(self, urls: list[str]) -> bool:
        self.events.append(("fetch", tuple(urls)))
        self.browser_calls.append(list(urls))
        if self.fetch_error is not None:
            raise self.fetch_error
        return self.fetch_ok

    def _do_http_fallback_fetch(self, urls: list[str], proxy_url: str, ca_path: str) -> bool:
        self.events.append(("fallback", tuple(urls)))
        self.fallback_calls.append((list(urls), proxy_url, ca_path))
        return self.fetch_ok

    def _refresh_target_tree(self) -> None:
        self.events.append(("refresh_tree",))

    def call_after_refresh(self, callback, *args) -> None:  # noqa: ANN001
        self.after_refresh.append((callback, args))

    def notify(self, message: str, **kwargs) -> None:  # noqa: ANN003
        self.notices.append((message, kwargs))

    def run_worker(self, coro, **kwargs) -> None:  # noqa: ANN001, ANN003
        self.workers.append(coro.cr_code.co_name)
        if inspect.iscoroutine(coro):
            coro.close()


async def _no_sleep(_delay: float) -> None:
    return None


@pytest.mark.asyncio
async def test_seed_pending_urls_orders_switch_before_proxy_and_fetch(monkeypatch) -> None:
    monkeypatch.setattr(
        app_startup,
        "asyncio",
        SimpleNamespace(
            sleep=_no_sleep,
            get_running_loop=asyncio.get_running_loop,
            wait_for=asyncio.wait_for,
        ),
    )
    monkeypatch.setattr(
        "pentool.tui.mixins.auto_scope._force_scope_host", lambda host, app: app.events.append(("scope", host))
    )
    app = _SeedApp(browser=True)

    await app_startup._seed_pending_urls(app, ["https://example.com/"])

    kinds = [event[0] for event in app.events]
    assert kinds.index("switch") < kinds.index("start_proxy") < kinds.index("fetch")
    assert kinds.index("switch") < kinds.index("pending") < kinds.index("fetch")
    assert ("ensure", "target") in app.events
    assert isinstance(app.posted[0], SendUrlToTarget)
    assert app.posted[0].req.url == "https://example.com/"
    assert app.browser_calls == [["https://example.com/"]]
    assert app.after_refresh and app.after_refresh[0][0] == app._refresh_target_tree
    assert ("finalize", (10, 11)) in app.events
    assert app.notices[-1][0] == "New project for 1 URL(s) — proxy on, ready to audit."


@pytest.mark.asyncio
async def test_seed_pending_urls_no_browser_runs_plain_http_fallback(monkeypatch) -> None:
    monkeypatch.setattr(
        app_startup,
        "asyncio",
        SimpleNamespace(
            sleep=_no_sleep,
            get_running_loop=asyncio.get_running_loop,
            wait_for=asyncio.wait_for,
        ),
    )
    monkeypatch.setattr("pentool.tui.mixins.auto_scope._force_scope_host", lambda host, app: None)
    app = _SeedApp(browser=False)

    await app_startup._seed_pending_urls(app, ["http://target.test/"])

    assert app.browser_calls == []
    assert len(app.fallback_calls) == 1
    urls_arg, proxy_url_arg, ca_path_arg = app.fallback_calls[0]
    assert urls_arg == ["http://target.test/"]
    assert proxy_url_arg == "http://127.0.0.1:8080"
    assert ca_path_arg.replace("\\", "/") == "/certs/ca.crt"
    assert app.after_refresh and app.after_refresh[0][0] == app._refresh_target_tree
    assert app.notices[-1][0] == "New project for 1 URL(s) — proxy on, ready to audit."


@pytest.mark.asyncio
async def test_seed_pending_urls_aborts_when_project_switch_fails(monkeypatch) -> None:
    monkeypatch.setattr(app_startup, "asyncio", SimpleNamespace(sleep=_no_sleep))
    exceptions: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "exception", lambda msg, *a, **k: exceptions.append((msg, a)))
    app = _SeedApp(fail_switch=True)

    await app_startup._seed_pending_urls(app, ["https://example.com/"])

    assert any("new project create failed" in str(msg) for msg, _a in exceptions)
    assert [event[0] for event in app.events] == ["path", "switch"]
    assert app.notices == []


@pytest.mark.asyncio
async def test_seed_pending_urls_logs_target_and_proxy_failures_and_continues(monkeypatch) -> None:
    monkeypatch.setattr(
        app_startup,
        "asyncio",
        SimpleNamespace(
            sleep=_no_sleep,
            get_running_loop=asyncio.get_running_loop,
            wait_for=asyncio.wait_for,
        ),
    )
    monkeypatch.setattr("pentool.tui.mixins.auto_scope._force_scope_host", lambda host, app: None)
    exceptions: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "exception", lambda msg, *a, **k: exceptions.append((msg, a)))
    app = _SeedApp(browser=True)
    app.ensure_error = RuntimeError("target not mountable")
    app.start_error = RuntimeError("proxy broken")

    await app_startup._seed_pending_urls(app, ["https://example.com/"])

    messages = [str(msg) for msg, _a in exceptions]
    assert any("Target screen not mounted" in m for m in messages)
    assert any("proxy start failed" in m for m in messages)
    assert app.browser_calls == [["https://example.com/"]]
    assert app.notices[-1][0].endswith("ready to audit.")


@pytest.mark.asyncio
async def test_seed_pending_urls_fetch_error_notifies_through_err_and_finalizes(monkeypatch) -> None:
    monkeypatch.setattr(
        app_startup,
        "asyncio",
        SimpleNamespace(
            sleep=_no_sleep,
            get_running_loop=asyncio.get_running_loop,
            wait_for=asyncio.wait_for,
        ),
    )
    monkeypatch.setattr("pentool.tui.mixins.auto_scope._force_scope_host", lambda host, app: None)
    errors: list[tuple] = []
    monkeypatch.setattr("pentool.core.error_guard.err", lambda exc, ctx, widget, **kw: errors.append((ctx, widget, kw)))
    app = _SeedApp(browser=True)
    app.fetch_error = RuntimeError("fetch exploded")

    await app_startup._seed_pending_urls(app, ["https://example.com/"])

    assert errors == [("--url browser fetch failed", app, {"severity": "warning"})]
    assert ("finalize", (10, 11)) in app.events
    assert app.notices[-1][0].startswith("New project for 1 URL(s)")


@pytest.mark.asyncio
async def test_seed_pending_urls_ai_flag_starts_worker_and_persists(monkeypatch) -> None:
    monkeypatch.setattr(
        app_startup,
        "asyncio",
        SimpleNamespace(
            sleep=_no_sleep,
            get_running_loop=asyncio.get_running_loop,
            wait_for=asyncio.wait_for,
        ),
    )
    monkeypatch.setattr("pentool.tui.mixins.auto_scope._force_scope_host", lambda host, app: None)
    started: list[tuple] = []

    def _start_ai(cfg, **kwargs):  # noqa: ANN001, ANN003, ANN202
        started.append((cfg, kwargs))
        return _noop()

    cfg = SimpleNamespace(ai_enabled=False)
    monkeypatch.setattr("pentool.services.ai.factory.start_ai", _start_ai)
    monkeypatch.setattr("pentool.core.config.get_config", lambda: cfg)
    app = _SeedApp(browser=True, ai=True)

    await app_startup._seed_pending_urls(app, ["https://example.com/"])

    assert started == [(app._cfg, {"_force": True})]
    assert cfg.ai_enabled is True
    assert app.workers == ["_noop"]


# ── browser / HTTP fallback fetch ────────────────────────────────────────────


def test_browser_fetch_falls_back_when_lightpanda_missing(monkeypatch) -> None:
    app = SimpleNamespace(
        _proxy=SimpleNamespace(is_running=True, host="127.0.0.1", port=8080),
        _cfg=SimpleNamespace(cert_dir="/certs"),
        _do_http_fallback_fetch=lambda urls, proxy_url, ca_path: (urls, proxy_url, ca_path),
    )
    monkeypatch.setattr("pentool.utils.lightpanda.find_lightpanda_binary", lambda: None)

    result = app_startup._do_browser_fetch_sync(app, ["http://example.invalid/"])

    result = app_startup._do_browser_fetch_sync(app, ["http://example.invalid/"])
    assert result[0] == ["http://example.invalid/"]
    assert result[1] == "http://127.0.0.1:8080"
    assert result[2].replace("\\", "/") == "/certs/ca.crt"


def test_browser_fetch_waits_for_proxy_then_runs_lightpanda(monkeypatch) -> None:
    sleeps: list[float] = []

    def _sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("time.sleep", _sleep)
    proxy = SimpleNamespace(is_running=False, host="127.0.0.1", port=8080)
    app = SimpleNamespace(
        _proxy=proxy,
        _cfg=SimpleNamespace(cert_dir="/certs"),
        _do_http_fallback_fetch=lambda *a: False,
    )
    assert app_startup._do_browser_fetch_sync(app, ["http://x/"]) is False
    assert 50 <= len(sleeps) <= 51

    calls: list[tuple] = []
    monkeypatch.setattr("pentool.utils.lightpanda.find_lightpanda_binary", lambda: "lightpanda-bin")
    monkeypatch.setattr(app_startup, "lightpanda_args", lambda: ["--extra"])
    monkeypatch.setattr("os.path.isfile", lambda path: path.endswith("ca.crt"))

    class _Result:
        returncode = 0
        stdout = "html output"
        stderr = ""

    def _run(cmd, **kwargs):  # noqa: ANN001, ANN003
        calls.append((cmd, kwargs))
        return _Result()

    monkeypatch.setattr("subprocess.run", _run)
    proxy.is_running = True
    result = app_startup._do_browser_fetch_sync(app, ["example.com"])
    assert result is True
    cmd, kwargs = calls[0]
    assert cmd[:4] == ["lightpanda-bin", "fetch", "https://example.com", "--dump"]
    assert "--ca-cert" in cmd and "--extra" in cmd
    assert kwargs == {"capture_output": True, "text": True, "timeout": 120}


def test_browser_fetch_failure_variants_log_and_return_false(monkeypatch) -> None:
    proxy = SimpleNamespace(is_running=True, host="127.0.0.1", port=8080)
    app = SimpleNamespace(
        _proxy=proxy,
        _cfg=SimpleNamespace(cert_dir="/certs"),
        _do_http_fallback_fetch=lambda *a: False,
    )
    warnings: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "warning", lambda msg, *a, **k: warnings.append((msg, a)))
    monkeypatch.setattr("pentool.utils.lightpanda.find_lightpanda_binary", lambda: "bin")
    monkeypatch.setattr(app_startup, "lightpanda_args", lambda: [])

    class _Result:
        returncode = 2
        stdout = ""
        stderr = "first line\nerror detail"

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _Result())
    assert app_startup._do_browser_fetch_sync(app, ["http://x/"]) is False
    assert any("lightpanda exited" in str(msg) and 2 in args for msg, args in warnings)

    def _timeout(*a, **k):  # noqa: ANN001, ANN002, ANN003
        raise subprocess.TimeoutExpired("cmd", 1)

    monkeypatch.setattr("subprocess.run", _timeout)
    assert app_startup._do_browser_fetch_sync(app, ["http://x/"]) is False
    assert any("timed out" in str(msg) for msg, _a in warnings)

    def _boom(*a, **k):  # noqa: ANN001, ANN002, ANN003
        raise RuntimeError("spawn failed")

    monkeypatch.setattr("subprocess.run", _boom)
    assert app_startup._do_browser_fetch_sync(app, ["http://x/"]) is False
    assert any("capture error" in str(msg) for msg, _a in warnings)


def test_http_fallback_fetch_counts_successful_urls(monkeypatch) -> None:
    class _Response:
        def __init__(self, status: int) -> None:
            self.status = status

        def read(self, size: int) -> bytes:  # noqa: ARG002
            return b"ok"

        def __enter__(self):  # noqa: ANN204
            return self

        def __exit__(self, *exc) -> None:  # noqa: ANN002
            return None

    class _Opener:
        def __init__(self) -> None:
            self.addheaders: list[tuple[str, str]] = []
            self.opened: list[str] = []

        def open(self, url: str, timeout: int):  # noqa: ANN201
            self.opened.append(url)
            if "bad" in url:
                raise RuntimeError("refused")
            return _Response(200)

    opener = _Opener()
    monkeypatch.setattr("ssl.create_default_context", lambda cafile=None: object())
    monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: opener)
    monkeypatch.setattr(app_startup, "get_headers", lambda: {})
    warnings: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "warning", lambda msg, *a, **k: warnings.append((msg, a)))

    app = SimpleNamespace()
    ok = app_startup._do_http_fallback_fetch(
        app, ["example.com", "http://bad.test/"], "http://127.0.0.1:8080", "/no/ca.crt"
    )

    assert ok is True
    assert opener.opened == ["https://example.com", "http://bad.test/"]
    assert opener.addheaders[0][0] == "User-Agent"
    assert warnings and "HTTP-фолбэк не смог забрать" in str(warnings[0][0])


# ── target helpers and update checks ─────────────────────────────────────────


def test_refresh_target_tree_and_project_path(tmp_path, monkeypatch) -> None:
    calls: list[str] = []
    app = SimpleNamespace(
        require_module_screen=lambda module_id: SimpleNamespace(_refresh_tree=lambda: calls.append(module_id))
    )
    app_startup._refresh_target_tree(app)
    assert calls == ["target"]

    debug: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))

    def _missing(_module_id: str):  # noqa: ANN202
        raise RuntimeError("target missing")

    app.require_module_screen = _missing
    app_startup._refresh_target_tree(app)
    assert debug and "Target tree not refreshed" in str(debug[0][0])

    cfg = SimpleNamespace(projects_dir=str(tmp_path / "projects"))
    app2 = SimpleNamespace(_cfg=cfg)
    path = app_startup._project_path_for_target(app2, "https://example.com/login")
    assert Path(path).parent == tmp_path / "projects"
    assert Path(path).parent.is_dir()
    assert Path(path).name.startswith("example.com_")
    assert Path(path).suffix == ".db"
    assert Path(app_startup._project_path_for_target(app2, "...")).name.startswith("target_")


@pytest.mark.asyncio
async def test_check_for_updates_and_pro_update_paths(monkeypatch) -> None:
    async def _no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    notices: list[tuple] = []
    app = SimpleNamespace(notify=lambda message, **kw: notices.append((message, kw)))

    class _Info:
        def __init__(self, has_update: bool, latest: str = "9.9.9") -> None:
            self.has_update = has_update
            self.latest_version = latest

    async def _check_update(has_update: bool = True):  # noqa: ANN202
        return _Info(has_update)

    monkeypatch.setattr("pentool.core.updater.check_update_async", _check_update)
    await app_startup._check_for_updates(app)
    assert notices and "New version available: 9.9.9" in notices[-1][0]

    notices.clear()

    async def _check_update_none():  # noqa: ANN202
        return _Info(False)

    monkeypatch.setattr("pentool.core.updater.check_update_async", _check_update_none)
    await app_startup._check_for_updates(app)
    assert notices == []

    debug: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))

    async def _fail_update():  # noqa: ANN202
        raise RuntimeError("offline")

    monkeypatch.setattr("pentool.core.updater.check_update_async", _fail_update)
    await app_startup._check_for_updates(app)
    assert debug and "update check failed" in str(debug[0][0])

    class _Result:
        def __init__(self, *, updated: bool = False, warning: str = "") -> None:
            self.updated = updated
            self.warning = warning

    async def _pro_updated() -> _Result:
        return _Result(updated=True)

    monkeypatch.setattr("pentool.core.license.check_and_update_pro_package", _pro_updated)
    await app_startup._check_for_pro_update(app)
    assert notices and "PRO package updated" in notices[-1][0]

    notices.clear()

    async def _pro_warning() -> _Result:
        return _Result(warning="incompatible")

    monkeypatch.setattr("pentool.core.license.check_and_update_pro_package", _pro_warning)
    await app_startup._check_for_pro_update(app)
    assert notices and notices[-1][0] == "incompatible"

    async def _pro_fail() -> _Result:
        raise RuntimeError("license check failed")

    monkeypatch.setattr("pentool.core.license.check_and_update_pro_package", _pro_fail)
    await app_startup._check_for_pro_update(app)
    assert any("PRO update check failed" in str(msg) for msg, _a in debug)


# ── startup helpers ──────────────────────────────────────────────────────────


def test_freeze_gc_and_release_pyarrow_helpers(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr("gc.freeze", lambda: calls.append("freeze"))
    monkeypatch.setattr("gc.get_count", lambda: (1, 2, 3))
    app_startup._freeze_gc_after_startup(None)
    assert calls == ["freeze"]

    debug: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))

    def _broken_freeze() -> None:
        raise RuntimeError("gc unavailable")

    monkeypatch.setattr("gc.freeze", _broken_freeze)
    app_startup._freeze_gc_after_startup(None)
    assert debug and "gc: freeze failed" in str(debug[0][0])

    decays: list[int] = []
    monkeypatch.setitem(sys.modules, "pyarrow", SimpleNamespace(jemalloc_set_decay_ms=decays.append))
    app_startup._release_pyarrow_thread()
    assert decays == [0]

    def _no_jemalloc(_ms: int) -> None:
        raise RuntimeError("no jemalloc")

    monkeypatch.setitem(sys.modules, "pyarrow", SimpleNamespace(jemalloc_set_decay_ms=_no_jemalloc))
    app_startup._release_pyarrow_thread()
    assert any("jemalloc decay not configured" in str(msg) for msg, _a in debug)


def test_setup_faulthandler_enables_and_registers(monkeypatch, tmp_path) -> None:
    calls: list[tuple] = []
    fake_fh = SimpleNamespace(
        enable=lambda **kw: calls.append(("enable", kw)), register=lambda *a, **kw: calls.append(("register", a, kw))
    )
    fake_signal = SimpleNamespace(SIGUSR1="usr1", SIGUSR2="usr2")
    monkeypatch.setitem(sys.modules, "faulthandler", fake_fh)
    monkeypatch.setitem(sys.modules, "signal", fake_signal)
    log_path = tmp_path / "crash.log"

    app_startup._setup_faulthandler(str(log_path))

    assert calls[0][0] == "enable" and calls[0][1]["all_threads"] is True
    assert [call[1][0] for call in calls if call[0] == "register"] == ["usr1", "usr2"]
    assert all(call[2]["chain"] is False for call in calls if call[0] == "register")

    debug: list[tuple] = []
    monkeypatch.setattr(app_startup.logger, "debug", lambda msg, *a, **k: debug.append((msg, a)))
    monkeypatch.setitem(
        sys.modules,
        "faulthandler",
        SimpleNamespace(enable=lambda **kw: (_ for _ in ()).throw(RuntimeError("disabled"))),
    )
    app_startup._setup_faulthandler(str(log_path))
    assert debug and "faulthandler setup skipped" in str(debug[0][0])


# ── App delegates ────────────────────────────────────────────────────────────


def test_app_keeps_thin_startup_delegates(monkeypatch) -> None:
    calls: list[tuple] = []

    def _make_async(name):
        async def _fn(app, *args):  # noqa: ANN001, ANN202
            calls.append((name, app, args))
            return "async-result"

        return _fn

    def _make_sync(name):
        def _fn(app, *args):  # noqa: ANN001, ANN202
            calls.append((name, app, args))
            return "sync-result"

        return _fn

    async def _on_mount(app):  # noqa: ANN001
        calls.append(("on_mount", app, ()))

    monkeypatch.setattr(app_startup, "on_mount", _on_mount)
    for name in (
        "_auto_open_last_project",
        "_store_pending_history_rows",
        "_finalize_pending_history_rows",
        "_seed_pending_urls",
        "_check_for_updates",
        "_check_for_pro_update",
    ):
        monkeypatch.setattr(app_startup, name, _make_async(name))
    for name in (
        "_freeze_gc_after_startup",
        "_do_browser_fetch_sync",
        "_do_http_fallback_fetch",
        "_project_path_for_target",
    ):
        monkeypatch.setattr(app_startup, name, _make_sync(name))

    app = object.__new__(PentoolApp)
    asyncio.run(PentoolApp.on_mount(app))
    asyncio.run(PentoolApp._auto_open_last_project(app))
    asyncio.run(PentoolApp._store_pending_history_rows(app, ["u"]))
    asyncio.run(PentoolApp._finalize_pending_history_rows(app, [1]))
    asyncio.run(PentoolApp._seed_pending_urls(app, ["u"]))
    asyncio.run(PentoolApp._check_for_updates(app))
    asyncio.run(PentoolApp._check_for_pro_update(app))
    PentoolApp._freeze_gc_after_startup(app)
    assert PentoolApp._do_browser_fetch_sync(app, ["u"]) == "sync-result"
    assert PentoolApp._do_http_fallback_fetch(app, ["u"], "proxy", "ca") == "sync-result"
    assert PentoolApp._project_path_for_target(app, "u") == "sync-result"
    names = [name for name, _app, _args in calls]
    assert names[0] == "on_mount"
    assert set(names) == {
        "on_mount",
        "_auto_open_last_project",
        "_store_pending_history_rows",
        "_finalize_pending_history_rows",
        "_seed_pending_urls",
        "_check_for_updates",
        "_check_for_pro_update",
        "_freeze_gc_after_startup",
        "_do_browser_fetch_sync",
        "_do_http_fallback_fetch",
        "_project_path_for_target",
    }
    assert all(call_app is app for _name, call_app, _args in calls)
    assert ("_store_pending_history_rows", app, (["u"],)) in calls
    assert ("_do_http_fallback_fetch", app, (["u"], "proxy", "ca")) in calls
    assert "on_mount" in PentoolApp.__dict__, "Textual needs on_mount directly on the App class"


def test_app_subscribe_bus_handlers_registers_all_handlers(monkeypatch) -> None:
    bus = _Bus()
    monkeypatch.setattr("pentool.tui.app.get_event_bus", lambda: bus)
    app = _FakeApp()

    PentoolApp._subscribe_bus_handlers(app)

    assert [event for event, _handler in bus.subscriptions] == [
        FindingDiscovered,
        ScanStarted,
        ScanFinished,
        ScanProgressEvent,
        PassiveScanToggled,
        ProxyRequestCaptured,
        ProxyRequestCompleted,
        ReconDiscovered,
    ]
    assert all(handler.__self__ is app for _event, handler in bus.subscriptions)
