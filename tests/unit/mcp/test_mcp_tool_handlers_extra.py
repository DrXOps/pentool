"""Unit tests: MCP tool handlers (proxy/scanner/spider/intruder/repeater) with fakes.

All external boundaries (services, sockets, event loop, jobs, licence) are
replaced with in-memory doubles; no network, subprocesses or real servers.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import types
from datetime import datetime, timezone

import pytest

from pentool.mcp.handlers import (
    intruder_tools,
    proxy_tools,
    repeater_tools,
    scanner_tools,
    spider_tools,
)


class _FakeRT:
    def __init__(self, apis=None, *, submit_override=None, export_dir=None, db_path=None):
        self.apis = dict(apis or {})
        self.submit_override = submit_override
        self.export_dir = export_dir
        self.db_path = db_path
        self.submit_kinds: list[str] = []
        self.job_results: list = []
        self.cancelled: list[str] = []
        self.job_views: dict = {}

    def api(self, name):
        value = self.apis[name]
        if isinstance(value, Exception):
            raise value
        return value

    def run(self, coro, timeout=30.0):
        if inspect.iscoroutine(coro):
            return asyncio.run(coro)
        return coro

    def submit_job(self, kind, factory):
        self.submit_kinds.append(kind)
        if self.submit_override is not None:
            return self.submit_override
        coro = factory()
        result = asyncio.run(coro) if inspect.iscoroutine(coro) else coro
        self.job_results.append(result)
        return {"id": f"{kind}-1", "kind": kind, "state": "running"}

    def job_view(self, jid):
        return self.job_views.get(jid)

    def cancel_job(self, jid):
        self.cancelled.append(jid)
        return True


class _FakeFuture:
    def __init__(self, *, result=None, done=False, exc=None):
        self._result = result
        self._done = done
        self._exc = exc
        self.callbacks = []

    def done(self):
        return self._done

    def add_done_callback(self, cb):
        self.callbacks.append(cb)

    def result(self, timeout=None):
        if self._exc is not None:
            raise self._exc
        return self._result

    def cancel(self):
        return True

    def cancelled(self):
        return False

    def exception(self):
        return self._exc


# ── proxy_tools ───────────────────────────────────────────────────────────────


class _FakeProxyApi:
    def __init__(self, *, running=False):
        self.running = running
        self.intercept = False
        self.forwarded = []
        self.dropped = []
        self.created = []
        self.server = None
        self.requests = []
        self.rules = []

    def get_status(self):
        return {"running": self.running, "port": 8080}

    def is_running(self):
        return self.running

    def get_port(self):
        return 8080

    def get_host(self):
        return "127.0.0.1"

    def get_intercept(self):
        return self.intercept

    def set_intercept(self, enabled):
        self.intercept = bool(enabled)

    def forward(self, req_id, modified_raw=None):
        self.forwarded.append((req_id, modified_raw))

    def drop(self, req_id):
        self.dropped.append(req_id)

    def get_requests(self, limit=100, method=None, host=None):
        return list(self.requests)[:limit]

    def get_match_replace_rules(self):
        return list(self.rules)

    def create_proxy(self, **kwargs):
        self.created.append(kwargs)
        return self.server

    def get_proxy(self):
        return self.server


class _FakeLoop:
    def __init__(self, running=False):
        self.running = running

    def is_running(self):
        return self.running

    def run_forever(self):
        self.running = True


def test_proxy_status_failure(monkeypatch):
    api = _FakeProxyApi()
    monkeypatch.setattr(api, "get_status", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert proxy_tools._proxy_status({}, _FakeRT({"proxy": api})) == {"error": "proxy_status_failed"}


def test_proxy_start_already_running_and_invalid_ports():
    api = _FakeProxyApi(running=True)
    rt = _FakeRT({"proxy": api})
    assert proxy_tools._proxy_start({}, rt) == {"error": "proxy_already_running", "port": 8080}

    api2 = _FakeProxyApi(running=False)
    rt2 = _FakeRT({"proxy": api2})
    assert proxy_tools._proxy_start({"port": "abc"}, rt2) == {"error": "invalid_arguments: proxy_start (port)"}
    assert proxy_tools._proxy_start({"port": 80}, rt2) == {"error": "invalid_arguments: proxy_start (port)"}
    assert proxy_tools._proxy_start({"port": 70000}, rt2) == {"error": "invalid_arguments: proxy_start (port)"}


def test_proxy_start_port_in_use(monkeypatch):
    api = _FakeProxyApi(running=False)
    rt = _FakeRT({"proxy": api})
    monkeypatch.setattr(rt, "db_path", None, raising=False)

    class _BusySock:
        def bind(self, addr):
            raise OSError("in use")

        def close(self):
            pass

    monkeypatch.setattr(proxy_tools.socket, "socket", lambda: _BusySock())
    assert proxy_tools._proxy_start({"port": 9000}, rt) == {"error": "proxy_port_in_use", "port": 9000}


def test_proxy_start_success_and_failure(monkeypatch):
    api = _FakeProxyApi(running=False)
    server = types.SimpleNamespace()

    async def _serve():
        return None

    server.serve_forever = _serve

    def _create_proxy(**kwargs):
        api.created.append(kwargs)
        api.server = server
        api.running = True
        return server

    api.create_proxy = _create_proxy
    cfg = types.SimpleNamespace(proxy_port=None, proxy_host="127.0.0.1", cert_dir="/certs")
    rt = _FakeRT({"proxy": api}, db_path="db.sqlite")
    rt.cfg = cfg
    fut = _FakeFuture(done=False)
    monkeypatch.setattr(proxy_tools, "_ensure_proxy_loop", lambda: object())

    def _run_coro(coro, loop):
        coro.close()
        return fut

    monkeypatch.setattr(proxy_tools.asyncio, "run_coroutine_threadsafe", _run_coro)
    monkeypatch.setattr(proxy_tools.time, "sleep", lambda s: None)

    class _FreeSock:
        def bind(self, addr):
            self.addr = addr

        def close(self):
            pass

    monkeypatch.setattr(proxy_tools.socket, "socket", lambda: _FreeSock())
    result = proxy_tools._proxy_start({}, rt)
    assert result == {"running": True, "host": "127.0.0.1", "port": 8080}
    assert api.created == [{"host": "127.0.0.1", "port": 8080, "cert_dir": "/certs", "db_path": "db.sqlite"}]

    # Start never becomes running and the future is done -> proxy_start_failed.
    api2 = _FakeProxyApi(running=False)
    api2.create_proxy = lambda **kw: types.SimpleNamespace(serve_forever=_serve)
    rt2 = _FakeRT({"proxy": api2})
    monkeypatch.setattr(proxy_tools, "socket", types.SimpleNamespace(socket=lambda: _FreeSock()))
    done_fut = _FakeFuture(done=True)
    monkeypatch.setattr(proxy_tools.asyncio, "run_coroutine_threadsafe", lambda coro, loop: (coro.close(), done_fut)[1])
    assert proxy_tools._proxy_start({"port": 9001}, rt2) == {"error": "proxy_start_failed"}

    # Unexpected exception -> generic failure.
    rt3 = _FakeRT({"proxy": RuntimeError("no api")})
    assert proxy_tools._proxy_start({"port": 9001}, rt3) == {"error": "proxy_start_failed"}


def test_proxy_loop_creation_and_reuse(monkeypatch):
    monkeypatch.setattr(proxy_tools, "_LOOP", None)
    monkeypatch.setattr(proxy_tools, "_THREAD", None)
    loop = _FakeLoop(running=False)
    created = []

    class _Thread:
        def __init__(self, target=None, name=None, daemon=None):
            self.target = target
            self.name = name
            self.daemon = daemon
            self.started = False
            created.append(self)

        def start(self):
            self.started = True
            self.target()

    monkeypatch.setattr(proxy_tools.asyncio, "new_event_loop", lambda: loop)
    monkeypatch.setattr(proxy_tools.asyncio, "set_event_loop", lambda lp: None)
    monkeypatch.setattr(proxy_tools.threading, "Thread", _Thread)
    monkeypatch.setattr(proxy_tools.time, "sleep", lambda s: None)

    first = proxy_tools._ensure_proxy_loop()
    assert first is loop
    assert created[0].started is True
    assert created[0].name == "pentool-mcp-proxy-loop"
    assert created[0].daemon is True

    second = proxy_tools._ensure_proxy_loop()
    assert second is loop
    assert len(created) == 1


def test_proxy_log_future_exception(monkeypatch):
    warnings = []
    monkeypatch.setattr(proxy_tools.logger, "warning", lambda msg, *a, **k: warnings.append(msg))
    cancelled = _FakeFuture()
    cancelled.cancelled = lambda: True
    proxy_tools._log_future_exception(cancelled)
    assert warnings == []

    failed = _FakeFuture(exc=RuntimeError("loop task failed"))
    proxy_tools._log_future_exception(failed)
    assert len(warnings) == 1
    assert "loop task failed" in warnings[0]

    ok = _FakeFuture(result={"ok": True})
    proxy_tools._log_future_exception(ok)
    assert len(warnings) == 1


def test_proxy_stop_paths(monkeypatch):
    api = _FakeProxyApi(running=True)
    api.server = types.SimpleNamespace(stop=lambda: None)
    rt = _FakeRT({"proxy": api})
    monkeypatch.setattr(proxy_tools, "_LOOP", _FakeLoop(running=True))

    async def _stop():
        return None

    api.server.stop = _stop
    fut = _FakeFuture(result=None)
    monkeypatch.setattr(proxy_tools.asyncio, "run_coroutine_threadsafe", lambda coro, loop: (coro.close(), fut)[1])
    assert proxy_tools._proxy_stop({}, rt) == {"stopped": True}

    # Timeout/cancelled future -> proxy_stop_failed.
    timeout_fut = _FakeFuture(exc=proxy_tools.concurrent.futures.TimeoutError())
    monkeypatch.setattr(
        proxy_tools.asyncio, "run_coroutine_threadsafe", lambda coro, loop: (coro.close(), timeout_fut)[1]
    )
    assert proxy_tools._proxy_stop({}, rt) == {"error": "proxy_stop_failed"}

    # No loop or no server -> proxy_stop_failed.
    monkeypatch.setattr(proxy_tools, "_LOOP", None)
    assert proxy_tools._proxy_stop({}, rt) == {"error": "proxy_stop_failed"}
    monkeypatch.setattr(proxy_tools, "_LOOP", _FakeLoop(running=True))
    api.server = None
    assert proxy_tools._proxy_stop({}, rt) == {"error": "proxy_stop_failed"}

    # Not running / exception.
    api.running = False
    assert proxy_tools._proxy_stop({}, rt) == {"error": "proxy_not_running"}
    bad_rt = _FakeRT({"proxy": RuntimeError("api down")})
    assert proxy_tools._proxy_stop({}, bad_rt) == {"error": "proxy_stop_failed"}


def test_proxy_intercept_list_summary_and_errors():
    api = _FakeProxyApi()
    ts = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    api.requests = [
        types.SimpleNamespace(
            id="r1",
            method="POST",
            url="https://example.com/" + "a" * 5000,
            timestamp=ts,
            state="waiting",
            is_https=True,
            is_websocket=False,
        ),
        types.SimpleNamespace(id="r2", method="GET", url="http://[bad", timestamp=123, state="", is_https=False),
    ]
    rt = _FakeRT({"proxy": api})
    result = proxy_tools._proxy_intercept_list({"limit": "not-int", "method": "GET", "host": "example.com"}, rt)
    assert result["total"] == 2
    first, second = result["items"]
    assert first["timestamp"] == ts.isoformat()
    assert len(first["url"]) == proxy_tools._MAX_BODY
    assert first["host"] == "example.com"
    assert first["is_https"] is True
    assert second["host"] == ""
    assert second["timestamp"] is None

    assert proxy_tools._proxy_intercept_list({}, _FakeRT({"proxy": RuntimeError("boom")})) == {
        "error": "proxy_intercept_list_failed"
    }


def test_proxy_intercept_forward_validation_and_scope(monkeypatch):
    api = _FakeProxyApi()
    rt = _FakeRT({"proxy": api})
    assert proxy_tools._proxy_intercept_forward({"url": "https://a.test/"}, rt) == {
        "error": "invalid_arguments: proxy_intercept_forward (req_id)"
    }
    assert proxy_tools._proxy_intercept_forward({"url": "https://a.test/", "req_id": "r1", "modified_raw": 5}, rt) == {
        "error": "invalid_arguments: proxy_intercept_forward (modified_raw)"
    }
    big = "x" * (proxy_tools._MAX_MODIFIED_RAW + 1)
    assert proxy_tools._proxy_intercept_forward(
        {"url": "https://a.test/", "req_id": "r1", "modified_raw": big}, rt
    ) == {"error": "modified_raw_too_large"}

    monkeypatch.setattr(proxy_tools.guard, "host_of", lambda value: "good.test")
    monkeypatch.setattr(proxy_tools.guard, "hosts_of", lambda value: ["evil.test"])
    denied = proxy_tools._proxy_intercept_forward(
        {"url": "https://good.test/", "req_id": "r1", "modified_raw": "GET / HTTP/1.1\r\nHost: evil.test\r\n\r\n"}, rt
    )
    assert denied["error"] == "scope_denied"
    assert denied["host"] == "evil.test"
    assert denied["tool"] == "proxy_intercept_forward"
    assert api.forwarded == []

    monkeypatch.setattr(proxy_tools.guard, "hosts_of", lambda value: ["good.test"])
    assert proxy_tools._proxy_intercept_forward(
        {"url": "https://good.test/", "req_id": "r1", "modified_raw": "GET / HTTP/1.1\r\nHost: good.test\r\n\r\n"}, rt
    ) == {"forwarded": True}
    assert api.forwarded == [("r1", "GET / HTTP/1.1\r\nHost: good.test\r\n\r\n")]

    assert proxy_tools._proxy_intercept_forward(
        {"url": "https://good.test/", "req_id": "r1"}, _FakeRT({"proxy": RuntimeError("boom")})
    ) == {"error": "proxy_intercept_forward_failed"}


def test_proxy_drop_and_intercept_set_errors():
    rt_bad = _FakeRT({"proxy": RuntimeError("boom")})
    assert proxy_tools._proxy_intercept_drop({}, rt_bad) == {
        "error": "invalid_arguments: proxy_intercept_drop (req_id)"
    }
    assert proxy_tools._proxy_intercept_drop({"req_id": "r1"}, rt_bad) == {"error": "proxy_intercept_drop_failed"}
    assert proxy_tools._proxy_intercept_set({"enabled": True}, rt_bad) == {"error": "proxy_intercept_set_failed"}


def test_proxy_match_replace_rules_summary_and_errors():
    @dataclasses.dataclass
    class _Rule:
        id: str
        match: str
        replace: str
        _private: str = "hidden"
        count: int = 2
        flag: bool = True
        none_value: object = None

    class _Plain:
        def __init__(self):
            self.name = "n" * 600
            self.number = 7
            self.ignored_list = [1, 2]

    api = _FakeProxyApi()
    api.rules = [_Rule("r1", "a", "b"), _Plain()]
    rt = _FakeRT({"proxy": api})
    listed = proxy_tools._proxy_match_replace({"action": "list"}, rt)
    assert listed["total"] == 2
    first, second = listed["items"]
    assert first == {"id": "r1", "match": "a", "replace": "b", "count": 2, "flag": True, "none_value": None}
    assert "_private" not in first
    assert len(second["name"]) == proxy_tools._MAX_STR
    assert second["number"] == 7
    assert "ignored_list" not in second

    assert proxy_tools._proxy_match_replace({"action": "bogus"}, rt) == {
        "error": "invalid_arguments: proxy_match_replace (action)"
    }
    assert proxy_tools._proxy_match_replace({}, _FakeRT({"proxy": RuntimeError("boom")})) == {
        "error": "proxy_match_replace_failed"
    }


def test_proxy_request_get_sanitizes_and_handles_errors(monkeypatch, tmp_path):
    api = _FakeProxyApi()
    rt = _FakeRT({"proxy": api}, db_path=str(tmp_path / "p.db"))
    entry = {
        "_hidden": "secret",
        "id": 1,
        "method": "GET",
        "url": "u" * 600,
        "request_body": "r" * 2500,
        "response_body": "ok",
        "status": 200,
        "note": None,
        "headers": {"X-Long": "h" * 600, "X-Num": 5, "X-Bool": True, "X-None": None, "X-List": [1]},
        "dropped": {"nested": {"a": 1}},
    }

    class _FakeService:
        def __init__(self, api_arg, db_path):
            self.api_arg = api_arg
            self.db_path = db_path
            self.closed = False
            self.initialized = False

        async def init_storage(self):
            self.initialized = True

        async def get_full_entry(self, row_id):
            self.row_id = row_id
            return entry

        async def close(self):
            self.closed = True

    instances = []

    def _factory(api_arg, db_path):
        svc = _FakeService(api_arg, db_path)
        instances.append(svc)
        return svc

    monkeypatch.setattr("pentool.services.proxy_service.ProxyService", _factory)
    result = proxy_tools._proxy_request_get({"id": "1"}, rt)
    assert instances[0].row_id == 1
    assert instances[0].initialized is True
    assert instances[0].closed is True
    assert "_hidden" not in result
    assert result["id"] == 1
    assert len(result["url"]) == proxy_tools._MAX_STR
    assert len(result["request_body"]) == proxy_tools._MAX_BODY_CHARS
    assert result["response_body"] == "ok"
    assert result["status"] == 200
    assert result["note"] is None
    assert result["headers"]["X-Num"] == 5
    assert result["headers"]["X-Bool"] is True
    assert result["headers"]["X-None"] is None
    assert len(result["headers"]["X-Long"]) == proxy_tools._MAX_STR
    assert "X-List" not in result["headers"]
    assert result["dropped"] == {}
    assert result["truncated"] is True

    assert proxy_tools._proxy_request_get({"id": "abc"}, rt) == {"error": "invalid_arguments: proxy_request_get (id)"}
    assert proxy_tools._proxy_request_get({"id": 1}, _FakeRT({"proxy": api})) == {"error": "no_project_database"}

    class _EmptyService(_FakeService):
        async def get_full_entry(self, row_id):
            return None

    monkeypatch.setattr("pentool.services.proxy_service.ProxyService", lambda a, d: _EmptyService(a, d))
    assert proxy_tools._proxy_request_get({"id": 2}, rt) == {"error": "request_not_found"}

    def _boom(*args):
        raise RuntimeError("service init failed")

    monkeypatch.setattr("pentool.services.proxy_service.ProxyService", _boom)
    assert proxy_tools._proxy_request_get({"id": 3}, rt) == {"error": "proxy_request_get_failed"}


# ── scanner_tools ─────────────────────────────────────────────────────────────


@pytest.fixture
def fake_scan_service(monkeypatch):
    state = {"instances": [], "configs": [], "spider_kwargs": []}

    class _FakeConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            state["configs"].append(kwargs)

    class _FakeService:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.stopped = False
            state["instances"].append(self)

        async def run(self, cfg):
            return [{"name": "f1"}, {"name": "f2"}]

        def request_stop(self):
            self.stopped = True

    class _FakeSpider:
        @classmethod
        def from_params(cls, **kwargs):
            state["spider_kwargs"].append(kwargs)
            return types.SimpleNamespace(source="spider")

    monkeypatch.setattr("pentool.services.scan_service.ScanConfig", _FakeConfig)
    monkeypatch.setattr("pentool.services.scan_service.ScanService", _FakeService)
    monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", _FakeSpider)
    return state


def test_scan_start_success_with_defaults_and_crawl(monkeypatch, fake_scan_service):
    scanner_tools._ACTIVE.clear()
    scanner_tools._LAST.clear()
    api = types.SimpleNamespace()
    rt = _FakeRT({"scanner": api}, db_path="proj.db")
    result = scanner_tools._scan_start(
        {
            "target": "https://example.com",
            "checks": ["sqli"],
            "threads": 3,
            "delay_sec": 0.5,
            "max_pages": 10,
            "max_rps": 2.0,
            "use_ai": True,
        },
        rt,
    )
    assert result == {"id": "scan-1", "kind": "scan", "state": "running"}
    assert scanner_tools._LAST["id"] == "scan-1"
    cfg = fake_scan_service["configs"][0]
    assert cfg["targets"] == ["https://example.com"]
    assert cfg["check_names"] == ["sqli"]
    assert cfg["threads"] == 3
    assert cfg["delay_sec"] == 0.5
    assert cfg["max_pages"] == 10
    assert cfg["max_rps"] == 2.0
    assert cfg["resume"] is True
    assert cfg["use_ai"] is True
    assert fake_scan_service["instances"][0].kwargs["spider_api"] is None
    assert fake_scan_service["instances"][0].kwargs["scanner_api"] is api
    assert rt.job_results[0] == {"findings": 2}
    assert scanner_tools._ACTIVE == {}

    rt2 = _FakeRT({"scanner": api}, db_path="proj.db")
    scanner_tools._scan_start({"target": "http://example.com", "crawl": True, "max_pages": 7}, rt2)
    assert fake_scan_service["spider_kwargs"][-1] == {"max_depth": 3, "max_pages": 7, "js_render": False}
    assert fake_scan_service["instances"][-1].kwargs["spider_api"].source == "spider"
    cfg2 = fake_scan_service["configs"][-1]
    assert cfg2["resume"] is False
    assert cfg2["threads"] == 5
    assert cfg2["delay_sec"] == 0.2
    assert cfg2["max_rps"] == 5.0


def test_scan_start_errors_and_pro_missing(fake_scan_service):
    rt = _FakeRT({"scanner": types.SimpleNamespace()})
    assert scanner_tools._scan_start({"target": "https://a.test", "threads": "bad"}, rt) == {
        "error": "scan_start_failed"
    }
    rt_pro = _FakeRT({"scanner": RuntimeError("pro_module_not_installed")})
    assert scanner_tools._scan_start({"target": "https://a.test"}, rt_pro) == {"error": "pro_module_not_installed"}
    rt_generic = _FakeRT({"scanner": RuntimeError("boom")})
    assert scanner_tools._scan_start({"target": "https://a.test"}, rt_generic) == {"error": "scan_start_failed"}


def test_scan_stop_stats_report(monkeypatch, tmp_path, fake_scan_service):
    scanner_tools._ACTIVE.clear()
    assert scanner_tools._scan_stop({}, None) == {"error": "no_active_scan"}
    svc = fake_scan_service["instances"][0] if fake_scan_service["instances"] else None
    if svc is None:
        svc = types.SimpleNamespace(stopped=False)
        svc.request_stop = lambda: setattr(svc, "stopped", True)
    scanner_tools._ACTIVE["current"] = svc
    assert scanner_tools._scan_stop({}, None) == {"stopped": True}
    assert svc.stopped is True
    scanner_tools._ACTIVE.clear()

    scanner_tools._ACTIVE["scan-9"] = types.SimpleNamespace(
        request_stop=lambda: (_ for _ in ()).throw(RuntimeError("pro_module_not_installed"))
    )
    assert scanner_tools._scan_stop({"scan_id": "scan-9"}, None) == {"error": "pro_module_not_installed"}
    scanner_tools._ACTIVE["scan-9"] = types.SimpleNamespace(
        request_stop=lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert scanner_tools._scan_stop({"scan_id": "scan-9"}, None) == {"error": "scan_stop_failed"}
    scanner_tools._ACTIVE.clear()

    class _ScannerApi:
        async def get_stats(self):
            return {"total": 3}

        async def generate_report(self, path, fmt):
            from pathlib import Path

            Path(path).write_text(f"report:{fmt}", encoding="utf-8")

    api = _ScannerApi()
    rt = _FakeRT({"scanner": api}, export_dir=str(tmp_path / "reports"))
    assert scanner_tools._scan_stats({}, rt) == {"total": 3}
    assert scanner_tools._scan_stats({}, _FakeRT({"scanner": RuntimeError("pro_module_not_installed")})) == {
        "error": "pro_module_not_installed"
    }
    assert scanner_tools._scan_stats({}, _FakeRT({"scanner": RuntimeError("boom")})) == {"error": "scan_stats_failed"}

    report = scanner_tools._scan_report({"format": "json"}, rt)
    assert report["format"] == "json"
    assert report["exists"] is True
    assert report["path"].endswith(".json")
    assert rt.export_dir in report["path"]

    assert scanner_tools._scan_report({"format": "json"}, _FakeRT({"scanner": api}, export_dir=None)) == {
        "error": "export_dir_not_configured"
    }
    assert scanner_tools._scan_report(
        {"format": "html"}, _FakeRT({"scanner": RuntimeError("boom")}, export_dir=str(tmp_path))
    ) == {"error": "scan_report_failed"}
    assert scanner_tools._scan_report(
        {"format": "csv"}, _FakeRT({"scanner": RuntimeError("pro_module_not_installed")}, export_dir=str(tmp_path))
    ) == {"error": "pro_module_not_installed"}


# ── spider_tools ──────────────────────────────────────────────────────────────


@pytest.fixture
def fake_spider(monkeypatch):
    state = {"params": [], "crawl_kwargs": [], "stopped": False, "result": None}

    class _FakeSpiderAPI:
        @classmethod
        def from_params(cls, **kwargs):
            state["params"].append(kwargs)
            api = cls()
            return api

        async def crawl(self, url, **kwargs):
            state["crawl_kwargs"].append((url, kwargs))
            if state["result"] is None:
                return types.SimpleNamespace(
                    pages=["https://a.test/", "https://a.test/x"],
                    forms=[1],
                    endpoints=[1, 2, 3],
                    js_files=["app.js"],
                )
            return state["result"]

        def stop(self):
            state["stopped"] = True

    monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", _FakeSpiderAPI)
    return state


def test_spider_crawl_success_and_active_cleanup(fake_spider):
    spider_tools._ACTIVE.clear()
    spider_tools._LAST.clear()
    rt = _FakeRT({}, db_path="db.sqlite")
    res = spider_tools._spider_crawl(
        {"url": "https://a.test", "max_depth": 2, "max_pages": 5, "concurrency": 2, "js_render": True}, rt
    )
    assert res == {"id": "spider-1", "kind": "spider", "state": "running"}
    assert spider_tools._LAST["id"] == "spider-1"
    assert fake_spider["params"] == [{"max_depth": 2, "max_pages": 5, "concurrency": 2, "js_render": True}]
    assert fake_spider["crawl_kwargs"] == [("https://a.test", {"db_path": "db.sqlite"})]
    assert rt.job_results[0] == {
        "pages": 2,
        "forms": 1,
        "endpoints": 3,
        "js_files": 1,
        "page_urls": ["https://a.test/", "https://a.test/x"],
    }
    assert spider_tools._ACTIVE == {}


def test_spider_crawl_submit_errors_and_busy(fake_spider):
    spider_tools._ACTIVE.clear()
    prev = types.SimpleNamespace(stop=lambda: None)
    spider_tools._ACTIVE["current"] = prev
    rt_busy = _FakeRT({}, submit_override={"error": "busy", "kind": "spider", "job_id": "spider-old"})
    assert spider_tools._spider_crawl({"url": "https://a.test"}, rt_busy) == {
        "error": "busy",
        "kind": "spider",
        "job_id": "spider-old",
    }
    assert spider_tools._ACTIVE["current"] is prev

    rt_bad = _FakeRT({}, submit_override="not-a-dict")
    assert spider_tools._spider_crawl({"url": "https://a.test"}, rt_bad) == {"error": "submit_failed"}
    assert spider_tools._ACTIVE["current"] is prev
    spider_tools._ACTIVE.clear()

    # Crawl result without pages falls back to empty lists.
    fake_spider["result"] = types.SimpleNamespace()
    rt_empty = _FakeRT({})
    spider_tools._spider_crawl({"url": "https://a.test"}, rt_empty)
    assert rt_empty.job_results[0] == {"pages": 0, "forms": 0, "endpoints": 0, "js_files": 0, "page_urls": []}

    # Crawl raising inside job surfaces as spider_crawl_failed.
    class _BoomSpider:
        @classmethod
        def from_params(cls, **kwargs):
            return cls()

        async def crawl(self, url, **kwargs):
            raise RuntimeError("crawl boom")

    import pentool.api.spider_api as spider_api_mod

    original = spider_api_mod.SpiderAPI
    spider_api_mod.SpiderAPI = _BoomSpider
    try:
        assert spider_tools._spider_crawl({"url": "https://a.test"}, _FakeRT({})) == {"error": "spider_crawl_failed"}
    finally:
        spider_api_mod.SpiderAPI = original


def test_spider_status_and_stop(fake_spider):
    spider_tools._LAST.clear()
    spider_tools._ACTIVE.clear()
    assert spider_tools._spider_status({}, None) == {"state": "idle"}
    rt = _FakeRT({})
    rt.job_views = {"spider-1": {"id": "spider-1", "state": "done"}}
    spider_tools._LAST["id"] = "spider-1"
    assert spider_tools._spider_status({}, rt) == {"id": "spider-1", "state": "done"}
    assert spider_tools._spider_status({"crawl_id": "missing"}, rt) == {"error": "job_not_found"}
    bad_rt = types.SimpleNamespace(job_view=lambda jid: (_ for _ in ()).throw(RuntimeError("boom")))
    assert spider_tools._spider_status({"crawl_id": "x"}, bad_rt) == {"error": "spider_status_failed"}

    assert spider_tools._spider_stop({}, None) == {"error": "no_active_crawl"}
    spider_tools._ACTIVE["current"] = fake_spider
    fake_spider_obj = types.SimpleNamespace(stopped=False)

    def _stop():
        fake_spider_obj.stopped = True

    fake_spider_obj.stop = _stop
    spider_tools._ACTIVE["current"] = fake_spider_obj
    assert spider_tools._spider_stop({}, None) == {"stopped": True}
    assert fake_spider_obj.stopped is True
    spider_tools._ACTIVE["current"] = types.SimpleNamespace(stop=lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert spider_tools._spider_stop({}, None) == {"error": "spider_stop_failed"}
    spider_tools._ACTIVE.clear()


# ── intruder_tools ────────────────────────────────────────────────────────────


@pytest.fixture
def fake_intruder(monkeypatch):
    state = {"configs": [], "started": [], "license": True}

    class _FakeAttackType:
        def __init__(self, value):
            self.value = value

    class _FakeConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            state["configs"].append(kwargs)

    class _FakeIntruderApi:
        def __init__(self):
            self.is_running = True
            self.actions = []
            self.results = []
            self.payload_items = []
            self.export_paths = []
            self.progress = (2, 10)

        async def start_attack(self, cfg):
            state["started"].append(cfg)
            return "attack-1"

        def get_progress(self):
            return self.progress

        def pause(self):
            self.actions.append("pause")
            return "paused"

        def resume(self):
            self.actions.append("resume")
            return "resumed"

        def stop(self):
            self.actions.append("stop")
            return "stopped"

        async def get_results_from_db(self, attack_id=None, limit=20):
            return self.results

        async def generate_numeric(self, start, end, step):
            return [f"n{i}" for i in range(start, end + 1, step)]

        async def generate_chars(self, charset, lo, hi):
            return list(self.payload_items)

        def export_csv(self, path):
            from pathlib import Path

            Path(path).write_text("a,b\n", encoding="utf-8")
            self.export_paths.append(path)

    api = _FakeIntruderApi()
    monkeypatch.setattr("pentool.api.intruder_api.AttackType", _FakeAttackType)
    monkeypatch.setattr("pentool.api.intruder_api.IntruderConfig", _FakeConfig)
    monkeypatch.setattr(
        intruder_tools,
        "get_session_license",
        lambda: types.SimpleNamespace(has_feature=lambda feature: state["license"]),
    )
    state["api"] = api
    return state


def test_intruder_plain_truncation():
    assert intruder_tools._plain({"a": "short", "b": 3, "c": None, "d": [1]}) == {"a": "short", "b": 3, "c": None}
    long = intruder_tools._plain({"a": "x" * 600, "b": 1})
    assert long["a"] == "x" * 500
    assert long["b"] == 1
    assert "truncated" not in long


def test_intruder_start_success_pro_and_free_clamp(fake_intruder):
    intruder_tools._LAST.clear()
    rt = _FakeRT({"intruder": fake_intruder["api"]})
    result = intruder_tools._intruder_start(
        {
            "template": "GET / HTTP/1.1\r\nHost: a.test\r\n\r\n",
            "attack_type": "sniper",
            "payload_sets": [["1", "2"]],
            "threads": 20,
            "delay_ms": 5,
        },
        rt,
    )
    assert result == {"id": "intruder-1", "kind": "intruder", "state": "running"}
    assert intruder_tools._LAST["id"] == "intruder-1"
    cfg = fake_intruder["configs"][0]
    assert cfg["threads"] == 20
    assert cfg["delay_ms"] == 5
    assert cfg["payload_sets"] == [["1", "2"]]
    assert cfg["attack_type"].value == "sniper"
    assert rt.job_results[0] == {"attack_id": "attack-1"}

    fake_intruder["license"] = False
    intruder_tools._intruder_start(
        {
            "template": "GET / HTTP/1.1\r\nHost: a.test\r\n\r\n",
            "attack_type": "cluster_bomb",
            "payload_sets": [["1"]],
            "threads": 20,
            "delay_ms": 5,
        },
        _FakeRT({"intruder": fake_intruder["api"]}),
    )
    clamped = fake_intruder["configs"][-1]
    assert clamped["threads"] == 5
    assert clamped["delay_ms"] == 100


def test_intruder_start_validation_and_errors(fake_intruder, monkeypatch):
    api = fake_intruder["api"]
    rt = _FakeRT({"intruder": api})
    tpl = "GET / HTTP/1.1\r\nHost: a.test\r\n\r\n"
    base = {"template": tpl, "attack_type": "sniper", "payload_sets": [["1"]]}

    assert intruder_tools._intruder_start(
        {"template": "x" * 16385, "attack_type": "sniper", "payload_sets": []}, rt
    ) == {"error": "template_too_large"}
    assert intruder_tools._intruder_start({"template": 5, "attack_type": "sniper", "payload_sets": []}, rt) == {
        "error": "template_too_large"
    }
    assert intruder_tools._intruder_start({"attack_type": "sniper", "payload_sets": []}, rt) == {
        "error": "invalid_arguments: intruder_start"
    }
    assert intruder_tools._intruder_start({"template": tpl, "attack_type": "sniper"}, rt) == {
        "error": "invalid_arguments: intruder_start"
    }

    monkeypatch.setattr(intruder_tools.guard, "hosts_of", lambda value: ["a.test", "b.test"])
    assert intruder_tools._intruder_start(base, rt) == {"error": "ambiguous_host", "hosts": ["a.test", "b.test"]}

    monkeypatch.setattr(intruder_tools.guard, "hosts_of", lambda value: ["a.test"])
    assert intruder_tools._intruder_start({**base, "attack_type": "nope"}, rt) == {
        "error": "invalid_arguments: intruder_start (attack_type)"
    }

    monkeypatch.setattr(intruder_tools.guard, "host_of", lambda value: "b.test")
    assert intruder_tools._intruder_start({**base, "target": "https://b.test"}, rt) == {
        "error": "target_mismatch",
        "target_host": "b.test",
        "template_host": "a.test",
    }
    assert intruder_tools._intruder_start({**base, "target": ""}, rt)["id"] == "intruder-1"

    assert intruder_tools._intruder_start({**base, "payload_sets": "not-list"}, rt) == {"error": "payload_too_large"}
    assert intruder_tools._intruder_start({**base, "payload_sets": [["x" * 2049]]}, rt) == {
        "error": "payload_too_large"
    }
    assert intruder_tools._intruder_start({**base, "payload_sets": [["1"] * 1001]}, rt) == {
        "error": "payload_too_large"
    }

    bad_rt = _FakeRT({"intruder": RuntimeError("api down")})
    assert intruder_tools._intruder_start(base, bad_rt) == {"error": "intruder_start_failed"}


def test_intruder_status_control_results(fake_intruder):
    assert intruder_tools._intruder_status({}, None) == {"state": "idle"}
    assert intruder_tools._intruder_status({"attack_id": "x"}, None) == {"state": "idle"}

    api = fake_intruder["api"]
    rt = _FakeRT({"intruder": api})
    rt.job_views = {"attack-1": {"id": "attack-1", "state": "running"}}
    status = intruder_tools._intruder_status({"attack_id": "attack-1"}, rt)
    assert status == {
        "id": "attack-1",
        "state": "running",
        "running": True,
        "progress": {"done": 2, "total": 10},
    }

    class _NoViewRT(_FakeRT):
        def job_view(self, jid):
            return None

    assert intruder_tools._intruder_status({"attack_id": "x"}, _NoViewRT({})) == {"error": "job_not_found"}

    rt_err = _FakeRT({"intruder": RuntimeError("down")})
    rt_err.job_views = {"a": {"id": "a", "state": "running"}}
    assert intruder_tools._intruder_status({"attack_id": "a"}, rt_err) == {"id": "a", "state": "running"}

    assert intruder_tools._intruder_control({"action": "bad"}, rt) == {
        "error": "invalid_arguments: intruder_control (action)"
    }
    intruder_tools._LAST.clear()
    assert intruder_tools._intruder_control({"action": "pause"}, rt) == {"action": "pause", "done": True}
    assert api.actions == ["pause"]
    intruder_tools._LAST["id"] = "intruder-1"
    assert intruder_tools._intruder_control({"action": "stop"}, rt) == {"action": "stop", "done": True}
    assert rt.cancelled == ["intruder-1"]

    bad_rt = _FakeRT({"intruder": RuntimeError("down")})
    assert intruder_tools._intruder_control({"action": "resume"}, bad_rt) == {"error": "intruder_control_failed"}

    @dataclasses.dataclass
    class _Result:
        id: int
        payload: str

    api.results = [_Result(1, "x" * 600), types.SimpleNamespace(id=2, payload="short")]
    res = intruder_tools._intruder_results({"limit": 5}, rt)
    assert res["total"] == 2
    assert res["items"][0]["id"] == 1
    assert res["items"][0]["payload"] == "x" * 500
    assert "truncated" not in res["items"][0]
    assert res["items"][1] == {"id": 2, "payload": "short"}

    assert intruder_tools._intruder_results({}, _FakeRT({"intruder": RuntimeError("x")})) == {
        "error": "intruder_results_failed"
    }


def test_intruder_payloads_and_export(fake_intruder, tmp_path):
    api = fake_intruder["api"]
    rt = _FakeRT({"intruder": api}, export_dir=str(tmp_path / "out"))
    assert intruder_tools._intruder_payloads({"kind": "bad"}, rt) == {
        "error": "invalid_arguments: intruder_payloads (kind)"
    }
    assert intruder_tools._intruder_payloads({"kind": "numeric", "start": "a", "end": 2}, rt) == {
        "error": "invalid_arguments: intruder_payloads (start/end)"
    }
    assert intruder_tools._intruder_payloads({"kind": "numeric", "start": 1, "end": 200000, "step": 1}, rt) == {
        "error": "payload_too_large",
        "hint": "estimated combinations exceed 100000",
    }
    numeric = intruder_tools._intruder_payloads({"kind": "numeric", "start": 1, "end": 5, "step": 2}, rt)
    assert numeric == {"items": ["n1", "n3", "n5"], "total": 3, "truncated": False}

    assert intruder_tools._intruder_payloads({"kind": "chars", "charset": "", "min_len": 1, "max_len": 2}, rt) == {
        "error": "invalid_arguments: intruder_payloads (charset/min_len/max_len)"
    }
    assert intruder_tools._intruder_payloads(
        {"kind": "chars", "charset": "abcdefghij", "min_len": 1, "max_len": 4}, rt
    ) == {
        "error": "payload_too_large",
        "hint": "estimated combinations exceed 1000",
    }
    api.payload_items = ["aa", "ab"]
    chars = intruder_tools._intruder_payloads({"kind": "chars", "charset": "ab", "min_len": 1, "max_len": 2}, rt)
    assert chars == {"items": ["aa", "ab"], "total": 2, "truncated": False}

    api.payload_items = [str(i) for i in range(1001)]
    trunc = intruder_tools._intruder_payloads({"kind": "chars", "charset": "ab", "min_len": 1, "max_len": 2}, rt)
    assert trunc["truncated"] is True
    assert trunc["total"] == 1000
    assert len(trunc["items"]) == 1000

    assert intruder_tools._intruder_payloads(
        {"kind": "numeric", "start": 1, "end": 2}, _FakeRT({"intruder": RuntimeError("x")})
    ) == {"error": "intruder_payloads_failed"}

    assert intruder_tools._intruder_export({}, _FakeRT({"intruder": api})) == {"error": "export_dir_not_configured"}
    exported = intruder_tools._intruder_export({}, rt)
    assert exported["exists"] is True
    assert exported["path"].endswith(".csv")
    assert rt.export_dir in exported["path"]

    assert intruder_tools._intruder_export({}, _FakeRT({"intruder": RuntimeError("x")}, export_dir=str(tmp_path))) == {
        "error": "intruder_export_failed"
    }


# ── repeater_tools ────────────────────────────────────────────────────────────


@dataclasses.dataclass
class _Entry:
    id: int
    tab_name: str
    method: str
    url: str
    request_body: str
    response_status: int
    response_body: str
    timestamp: datetime
    project_id: str
    extra_field: str = "ignored"


class _FakeRepeaterApi:
    def __init__(self):
        self.history = []
        self.tabs = []

    async def get_history(self, limit):
        self.limit = limit
        return self.history[:limit]

    async def get_tabs(self):
        return self.tabs


def test_repeater_plain_item_variants():
    entry = _Entry(
        id=1,
        tab_name="t",
        method="GET",
        url="https://a.test/" + "u" * 600,
        request_body="r" * 2500,
        response_status=200,
        response_body="ok",
        timestamp=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        project_id="p",
    )
    plain = repeater_tools._plain_item(
        entry, repeater_tools._ENTRY_FIELDS, body_fields=("request_body", "response_body")
    )
    assert plain["id"] == 1
    assert len(plain["url"]) == repeater_tools._MAX_ITEM_TEXT
    assert len(plain["request_body"]) == repeater_tools._MAX_HISTORY_BODY_CHARS
    assert plain["response_body"] == "ok"
    assert plain["timestamp"].startswith("2026-01-02T03:04:05")
    assert plain["truncated"] is True
    assert "extra_field" not in plain

    class _Iso:
        def isoformat(self):
            return "T" * 600

    class _Obj:
        def __init__(self):
            self.name = "n" * 600
            self.n = 4
            self.ts = _Iso()
            self.skip = [1]

    obj_plain = repeater_tools._plain_item(_Obj())
    assert len(obj_plain["name"]) == repeater_tools._MAX_ITEM_TEXT
    assert obj_plain["n"] == 4
    assert len(obj_plain["ts"]) == repeater_tools._MAX_ITEM_TEXT
    assert obj_plain["truncated"] is True
    assert "skip" not in obj_plain

    dict_plain = repeater_tools._plain_item({"a": "b", "c": 1})
    assert dict_plain == {"a": "b", "c": 1}


def test_repeater_send_success_and_shapes(monkeypatch):
    state = {"calls": []}

    class _FakeService:
        def __init__(self, repeater_api=None):
            self.api = repeater_api

        async def send_request(self, raw, tab_name="mcp", follow_redirects=False):
            state["calls"].append((raw, tab_name, follow_redirects))
            return state["response"]

    monkeypatch.setattr(repeater_tools, "RepeaterService", _FakeService)
    api = _FakeRepeaterApi()
    rt = _FakeRT({"repeater": api})
    raw = "GET / HTTP/1.1\r\nHost: a.test\r\n\r\n"

    class _Resp:
        status = 200
        headers = {"Content-Type": "text/plain", "X": "1"}
        body = b"hello"

    state["response"] = (_Resp(), 12.5, None)
    result = repeater_tools._repeater_send({"raw_request": raw, "tab_name": "t1", "follow_redirects": True}, rt)
    assert result == {
        "status": 200,
        "headers": [["Content-Type", "text/plain"], ["X", "1"]],
        "body": "hello",
        "elapsed_ms": 12.5,
        "truncated": False,
    }
    assert state["calls"] == [(raw, "t1", True)]

    # Pair-list headers and long string body are truncated.
    class _Resp2:
        status = 404
        headers = [("A", "1"), ("B", "2")]
        body = "b" * (repeater_tools._MAX_BODY_CHARS + 10)

    state["response"] = (_Resp2(), 3.0, None)
    result2 = repeater_tools._repeater_send({"raw_request": raw}, rt)
    assert result2["headers"] == [["A", "1"], ["B", "2"]]
    assert len(result2["body"]) == repeater_tools._MAX_BODY_CHARS
    assert result2["truncated"] is True

    # Err set or missing response -> repeater_failed.
    state["response"] = (None, 0.0, "boom")
    assert repeater_tools._repeater_send({"raw_request": raw}, rt) == {"error": "repeater_failed"}
    state["response"] = (None, 0.0, None)
    assert repeater_tools._repeater_send({"raw_request": raw}, rt) == {"error": "repeater_failed"}


def test_repeater_send_validation_and_errors(monkeypatch):
    rt = _FakeRT({})
    assert repeater_tools._repeater_send({"raw_request": 5}, rt) == {"error": "raw_request_too_large"}
    assert repeater_tools._repeater_send({"raw_request": "x" * (repeater_tools._MAX_RAW_REQUEST + 1)}, rt) == {
        "error": "raw_request_too_large"
    }
    assert repeater_tools._repeater_send({"raw_request": "GET /\r\nHost: a.test\r\n\r\n"}, rt) == {
        "error": "invalid_arguments: repeater_send (raw_request)"
    }
    raw = "GET / HTTP/1.1\r\nHost: a.test\r\n\r\n"
    monkeypatch.setattr(repeater_tools.guard, "hosts_of", lambda value: ["a.test", "b.test"])
    assert repeater_tools._repeater_send({"raw_request": raw}, rt) == {
        "error": "ambiguous_host",
        "hosts": ["a.test", "b.test"],
    }

    monkeypatch.setattr(repeater_tools.guard, "hosts_of", lambda value: ["a.test"])

    class _BoomService:
        def __init__(self, repeater_api=None):
            pass

        async def send_request(self, *args, **kwargs):
            raise RuntimeError("send failed")

    monkeypatch.setattr(repeater_tools, "RepeaterService", _BoomService)
    assert repeater_tools._repeater_send({"raw_request": raw}, rt) == {"error": "repeater_send_failed"}


def test_repeater_history_and_tabs(monkeypatch):
    api = _FakeRepeaterApi()
    entry = _Entry(
        id=1,
        tab_name="t",
        method="GET",
        url="https://a.test/",
        request_body="req",
        response_status=200,
        response_body="resp",
        timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
        project_id="p",
    )
    api.history = [entry, entry]
    rt = _FakeRT({"repeater": api})
    history = repeater_tools._repeater_history({"limit": "bad"}, rt)
    assert api.limit == 20
    assert history["total"] == 2
    assert history["items"][0]["method"] == "GET"
    assert "extra_field" not in history["items"][0]

    history2 = repeater_tools._repeater_history({"limit": 100}, rt)
    assert api.limit == 50
    assert history2["total"] == 2

    assert repeater_tools._repeater_history({}, _FakeRT({"repeater": RuntimeError("x")})) == {
        "error": "repeater_history_failed"
    }

    api.tabs = [types.SimpleNamespace(name="tab1", id=7)]
    tabs = repeater_tools._repeater_tabs({}, rt)
    assert tabs == {"items": [{"name": "tab1", "id": 7}], "total": 1}
    assert repeater_tools._repeater_tabs({}, _FakeRT({"repeater": RuntimeError("x")})) == {
        "error": "repeater_tabs_failed"
    }
