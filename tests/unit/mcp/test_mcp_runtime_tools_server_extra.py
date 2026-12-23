"""Unit tests: MCP runtime, dispatcher, legacy DB tools, sys tools and server.

All IO boundaries (project config, APIs, sqlite project DB in tmp_path, plugin
files in tmp_path, server stdio via StringIO) are faked or local; no network,
no subprocesses, no real event-loop servers beyond the runtime's own loop.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import sqlite3
import sys
import types

import pytest

from pentool.mcp import audit as audit_mod
from pentool.mcp import guard, server
from pentool.mcp import runtime as runtime_mod
from pentool.mcp import tools as tools_mod
from pentool.mcp.handlers import sys_tools
from pentool.mcp.runtime import RuntimeConfig


@pytest.fixture
def runtime_factory(monkeypatch):
    created = []

    def _make(config=None, cfg=None):
        if cfg is None:
            monkeypatch.setattr(runtime_mod.Runtime, "_load_cfg", staticmethod(lambda: None))
        rt = runtime_mod.Runtime(config=config, cfg=cfg)
        created.append(rt)
        return rt

    yield _make
    for rt in created:
        try:
            rt.shutdown()
        except Exception:
            pass


# ── runtime ───────────────────────────────────────────────────────────────────


def test_runtime_load_cfg_success_and_failure(monkeypatch):
    cfg = types.SimpleNamespace(db_path="x.db")
    monkeypatch.setattr("pentool.core.config.get_config", lambda: cfg)
    assert runtime_mod.Runtime._load_cfg() is cfg

    monkeypatch.setattr("pentool.core.config.get_config", lambda: (_ for _ in ()).throw(RuntimeError("bad cfg")))
    assert runtime_mod.Runtime._load_cfg() is None


def test_runtime_properties_and_scope(runtime_factory, monkeypatch):
    rt = runtime_factory(
        RuntimeConfig(
            db_path="cfg.db",
            export_dir="/exports",
            allowlist=["a"],
            unsafe_any_host=True,
            read_only=False,
            allow_active=True,
        )
    )
    assert rt.db_path == "cfg.db"
    assert rt.export_dir == "/exports"
    assert rt.read_only is False
    assert rt.allow_active is True
    assert rt.unsafe_any_host is True
    assert rt.allowed("a") is True
    assert rt.allowed("b") is False

    monkeypatch.setattr(guard, "scope_rules", lambda db_path: ["a.test"])
    monkeypatch.setattr(guard, "merge_scope", lambda *lists: ["merged"])
    assert rt.scope() == ["merged"]

    monkeypatch.setattr(guard, "check_scope", lambda tool, host, scope, unsafe: {"error": "scope_denied"})
    assert rt.check_target("t", "a.test") == {"error": "scope_denied"}

    monkeypatch.setattr(guard, "check_scope", lambda *a: None)
    assert rt.check_target("t", "") is None
    monkeypatch.setattr(guard, "exact_scope_match", lambda host, scope: True)
    assert rt.check_target("t", "a.test") is None
    monkeypatch.setattr(guard, "exact_scope_match", lambda host, scope: False)
    monkeypatch.setattr(guard, "check_target_ips", lambda host: {"error": "target_ip_denied"})
    assert rt.check_target("t", "evil.test") == {"error": "target_ip_denied"}


def test_runtime_api_lazy_creation_and_fallbacks(runtime_factory, monkeypatch):
    cfg = types.SimpleNamespace(db_path="proj.db", request_timeout=12, verify_ssl=False, scope=[])

    class _Api:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.calls = []

    class _OldApi:
        def __init__(self):
            self.kwargs = {}

    created = {}

    def _stub(name, cls):
        created[name] = cls
        return cls

    monkeypatch.setattr("pentool.api.proxy_api.ProxyAPI", _stub("proxy", _Api))
    monkeypatch.setattr("pentool.api.repeater_api.RepeaterAPI", _stub("repeater", _Api))
    monkeypatch.setattr("pentool.api.intruder_api.IntruderAPI", _stub("intruder", _Api))
    monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", _stub("spider", _Api))
    monkeypatch.setattr("pentool.api.target_api.TargetAPI", _stub("target", _Api))
    monkeypatch.setattr("pentool.api.scanner_api.ScannerAPI", _stub("scanner", _Api))
    rt = runtime_factory(cfg=cfg)
    assert rt.db_path == "proj.db"

    proxy = rt.api("proxy")
    assert proxy is rt.api("proxy")  # cached
    assert proxy.kwargs == {}
    repeater = rt.api("repeater")
    assert repeater.kwargs == {"db_path": "proj.db", "timeout": 12, "verify_ssl": False}
    intruder = rt.api("intruder")
    assert intruder.kwargs == {"db_path": "proj.db"}
    assert isinstance(rt.api("spider"), _Api)
    target = rt.api("target")
    assert target.kwargs == {"db_path": "proj.db"}
    scanner = rt.api("scanner")
    assert scanner.kwargs == {"db_path": "proj.db"}

    with pytest.raises(KeyError):
        rt.api("unknown")

    # TypeError fallbacks: old API constructors without keyword args are tried bare.
    class _PickRepeater:
        def __init__(self, *args, **kwargs):
            if kwargs:
                raise TypeError("no kwargs")

    class _PickIntruder:
        def __init__(self, *args, **kwargs):
            if kwargs:
                raise TypeError("no kwargs")

    class _PickTarget:
        def __init__(self, *args, **kwargs):
            if kwargs:
                raise TypeError("no kwargs")

    class _PickScanner:
        def __init__(self, *args, **kwargs):
            if kwargs:
                raise TypeError("no kwargs")

    monkeypatch.setattr("pentool.api.repeater_api.RepeaterAPI", _PickRepeater)
    monkeypatch.setattr("pentool.api.intruder_api.IntruderAPI", _PickIntruder)
    monkeypatch.setattr("pentool.api.target_api.TargetAPI", _PickTarget)
    monkeypatch.setattr("pentool.api.scanner_api.ScannerAPI", _PickScanner)
    rt2 = runtime_factory(cfg=cfg)
    assert isinstance(rt2.api("repeater"), _PickRepeater)
    assert isinstance(rt2.api("intruder"), _PickIntruder)
    assert isinstance(rt2.api("target"), _PickTarget)
    assert isinstance(rt2.api("scanner"), _PickScanner)

    # Missing PRO module -> RuntimeError sentinel.
    rt3 = runtime_factory(cfg=cfg)
    monkeypatch.setitem(sys.modules, "pentool.api.scanner_api", None)
    with pytest.raises(RuntimeError, match="pro_module_not_installed"):
        rt3.api("scanner")


def test_runtime_submit_and_jobs(runtime_factory, monkeypatch):
    rt = runtime_factory()
    monkeypatch.setattr(rt, "api", lambda name: types.SimpleNamespace(name=name))
    # scope() needs guard.merge_scope to work with scope_rules (empty db path)
    monkeypatch.setattr(guard, "scope_rules", lambda db: [])
    monkeypatch.setattr(guard, "merge_scope", lambda *lists: ["merged"])

    async def work_list():
        return [1, 2, 3]

    async def work_scalar():
        return "ok"

    async def work_dict():
        return {"x": 1}

    assert rt.submit(work_dict(), timeout=5) == {"x": 1}
    assert isinstance(rt.submit(work_dict()), object)
    assert rt.run(work_list()) == [1, 2, 3]

    # Job results normalise dict/list/scalar.
    submitted = rt.submit_job("list", work_list)
    assert submitted["id"] == "list-1"
    _deadline = 50
    for _ in range(_deadline):
        if rt.get_job("list-1").state != "running":
            break
        import time

        time.sleep(0.01)
    assert rt.get_job("list-1").result == {"items": [1, 2, 3]}

    rt.submit_job("scalar", work_scalar)
    import time

    for _ in range(50):
        if rt.get_job("scalar-2").state != "running":
            break
        time.sleep(0.01)
    assert rt.get_job("scalar-2").result == {"result": "ok"}

    # Factory failure marks the job errored and releases the slot.
    def _bad_factory():
        raise ValueError("factory failed")

    failed = rt.submit_job("bad", _bad_factory)
    assert failed == {"id": "bad-3", "kind": "bad", "state": "error", "error": "factory failed"}
    assert rt.get_job("bad-3").state == "error"
    assert rt.job_view("bad-3")["error"] == "factory failed"
    assert rt.job_view("missing") is None

    # Cancellation of a hanging coroutine.
    async def hang():
        await asyncio.sleep(10)

    rt.submit_job("hang", hang)
    assert rt.cancel_job("hang-4") in (True, False)
    assert rt.cancel_job("missing") is False
    rt.update_job_progress("missing", x=1)

    # Cancelled/completed future callbacks.
    class _Fut:
        def __init__(self, mode):
            self.mode = mode

        def result(self):
            if self.mode == "cancel":
                raise asyncio.CancelledError()
            if self.mode == "error":
                raise RuntimeError("job boom")
            return {"ok": True}

    job = runtime_mod.Job(id="cb", kind="k")
    rt._jobs["cb"] = job
    rt._slots["k"] = "cb"
    rt._on_job_done("cb", _Fut("cancel"))
    assert job.state == "cancelled"
    assert "k" not in rt._slots

    job2 = runtime_mod.Job(id="cb2", kind="k")
    rt._jobs["cb2"] = job2
    rt._on_job_done("cb2", _Fut("error"))
    assert job2.state == "error"
    assert "job boom" in job2.error

    job3 = runtime_mod.Job(id="cb3", kind="k")
    rt._jobs["cb3"] = job3
    rt._on_job_done("cb3", _Fut("ok"))
    assert job3.result == {"ok": True}
    assert job3.state == "done"


def test_runtime_shutdown_closes_apis_and_swallows_errors(runtime_factory, monkeypatch):
    rt = runtime_factory()
    closes = []

    class _AsyncCloseApi:
        async def close(self):
            closes.append("async")

    class _SyncCloseApi:
        def close(self):
            closes.append("sync")

    class _BadCloseApi:
        def close(self):
            raise RuntimeError("close boom")

    class _NoCloseApi:
        pass

    rt._apis = {
        "async": _AsyncCloseApi(),
        "sync": _SyncCloseApi(),
        "bad": _BadCloseApi(),
        "none": _NoCloseApi(),
    }

    rt._futures["x"] = types.SimpleNamespace(cancel=lambda: (_ for _ in ()).throw(RuntimeError("cancel failed")))
    rt._ensure_loop()
    rt.shutdown()
    assert closes == ["async", "sync"]
    assert rt._apis == {}
    assert rt._futures == {}
    assert rt._closed is True
    # Second shutdown is a no-op.
    rt.shutdown()

    # loop.stop failure is logged and swallowed during shutdown.
    rt2 = runtime_factory()
    loop = rt2._ensure_loop()
    monkeypatch.setattr(loop, "call_soon_threadsafe", lambda fn: (_ for _ in ()).throw(RuntimeError("stop failed")))
    rt2.shutdown()
    assert rt2._closed is True


# ── tools.py: legacy DB tools and call_tool pipeline ──────────────────────────


@pytest.fixture
def project_db(tmp_path):
    path = tmp_path / "project.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE scanner_tabs (id INTEGER PRIMARY KEY, tab_uid TEXT, tab_name TEXT, target_url TEXT, updated_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE vulnerabilities (id INTEGER PRIMARY KEY, type TEXT, name TEXT, severity TEXT, host TEXT, "
        "url TEXT, parameter TEXT, payload TEXT, evidence TEXT, timestamp TEXT)"
    )
    conn.execute(
        "CREATE TABLE requests (id INTEGER PRIMARY KEY, timestamp TEXT, host TEXT, method TEXT, url TEXT, "
        "status_code INTEGER, length INTEGER, mime_type TEXT)"
    )
    conn.execute("INSERT INTO scanner_tabs VALUES (1, 'tab-1', 'Scan', 'https://a.test', '2026-01-01')")
    conn.execute(
        "INSERT INTO vulnerabilities VALUES (1, 'xss', 'Reflected XSS', 'high', 'a.test', "
        "'https://a.test/?q=1', 'q', '<script>', 'ev', '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO requests VALUES (1, '2026-01-01', 'a.test', 'GET', 'https://a.test/', 200, 12, 'text/html')"
    )
    conn.commit()
    conn.close()
    return str(path)


def test_legacy_db_readers(project_db, tmp_path):
    rt = types.SimpleNamespace(db_path=project_db)
    status = tools_mod.scan_status({}, rt)
    assert status["state"] == "active"
    assert status["total"] == 1
    assert status["items"][0]["tab_uid"] == "tab-1"
    assert tools_mod.scan_status({"scan_id": "tab-1"}, rt)["total"] == 1
    assert tools_mod.scan_status({"scan_id": "nope"}, rt)["state"] == "idle"
    assert tools_mod.scan_status({}, None) == {
        "error": "project_database_not_configured",
        "items": [],
        "total": 0,
    }

    findings = tools_mod.findings_list({"severity": "high", "type": "xss", "limit": 5, "offset": 0}, rt)
    assert findings["total"] == 1
    assert findings["items"][0]["name"] == "Reflected XSS"
    assert findings["limit"] == 5
    assert tools_mod.findings_list({}, rt)["total"] == 1
    assert tools_mod.findings_list({}, None)["error"] == "project_database_not_configured"

    history = tools_mod.proxy_history({"host": "a.test", "method": "get", "status": 200, "limit": 1}, rt)
    assert history["total"] == 1
    assert history["items"][0]["host"] == "a.test"
    assert tools_mod.proxy_history({}, rt)["total"] == 1
    assert tools_mod.proxy_history({}, None)["error"] == "project_database_not_configured"

    info = tools_mod.project_info({}, rt)
    assert info == {"db_path": project_db, "configured": True, "findings": 1, "requests": 1}
    assert tools_mod.project_info({}, None) == {
        "db_path": None,
        "configured": False,
        "findings": None,
        "requests": None,
    }

    # Empty DB without tables -> table_not_found paths.
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    empty_rt = types.SimpleNamespace(db_path=str(empty))
    assert tools_mod.scan_status({}, empty_rt)["error"] == "table_not_found: scanner_tabs"
    assert tools_mod.findings_list({}, empty_rt)["error"] == "table_not_found: vulnerabilities"
    assert tools_mod.proxy_history({}, empty_rt)["error"] == "table_not_found: requests"
    assert tools_mod.project_info({}, empty_rt)["findings"] is None

    # Database error path (not a SQLite file).
    broken = tmp_path / "broken.db"
    broken.write_text("not sqlite", encoding="utf-8")
    broken_rt = types.SimpleNamespace(db_path=str(broken))
    assert tools_mod.scan_status({}, broken_rt)["error"] == "database_error"
    assert tools_mod.findings_list({}, broken_rt)["error"] == "database_error"
    assert tools_mod.proxy_history({}, broken_rt)["error"] == "database_error"
    assert tools_mod.project_info({}, broken_rt)["findings"] is None


def test_license_allows_feature_and_clean(monkeypatch):
    assert tools_mod._license_allows("nonexistent_read_tool") is True
    monkeypatch.setattr(
        "pentool.core.license.get_session_license",
        lambda: types.SimpleNamespace(has_feature=lambda feature: feature == "scanner_pro"),
    )
    assert tools_mod._license_allows_feature("scanner_pro") is True
    assert tools_mod._license_allows_feature("reports_pro") is False
    assert tools_mod._license_allows("scan_status") is True

    monkeypatch.setattr(
        "pentool.core.license.get_session_license",
        lambda: (_ for _ in ()).throw(RuntimeError("license broken")),
    )
    assert tools_mod._license_allows_feature("scanner_pro") is False

    assert tools_mod._clean("abc") == ("abc", False)
    assert tools_mod._clean(5) == (5, False)


def test_call_tool_pipeline_branches(monkeypatch):
    audits = []
    monkeypatch.setattr(
        audit_mod,
        "write_audit",
        lambda name, args, duration_ms, ok, **kwargs: audits.append((name, ok, kwargs.get("error"))),
    )
    handlers = {
        "fake_read": lambda args, rt: {"echo": args.get("x"), "items": [1]},
        "fake_active": lambda args, rt: {"ok": True},
        "fake_pro": lambda args, rt: {"ok": True},
        "fake_boom": lambda args, rt: (_ for _ in ()).throw(RuntimeError("boom")),
    }
    for name, fn in handlers.items():
        monkeypatch.setitem(tools_mod._HANDLERS, name, fn)
    monkeypatch.setitem(tools_mod._PRO_FEATURES, "fake_pro", "scanner_pro")
    monkeypatch.setattr(tools_mod, "ACTIVE_TOOL_NAMES", set(tools_mod.ACTIVE_TOOL_NAMES) | {"fake_active"})
    monkeypatch.setattr(tools_mod, "_license_allows_feature", lambda feature: feature != "scanner_pro")
    monkeypatch.setattr(guard, "clamp_args", lambda name, args: (dict(args), {"limit": 5} if "limit" in args else {}))

    class _RT:
        allowed_names = None
        read_only = True
        unsafe_any_host = False

        def allowed(self, name):
            return self.allowed_names is None or name in self.allowed_names

        def check_target(self, tool, host):
            if host == "denied.test":
                return {"error": "scope_denied", "host": host}
            return None

    rt = _RT()
    assert tools_mod.call_tool("missing_tool", {}, rt=rt) == {"error": "unknown_tool: missing_tool"}
    assert audits[-1] == ("missing_tool", False, "unknown_tool")

    rt.allowed_names = ["fake_other"]
    assert tools_mod.call_tool("fake_read", {}, rt=rt) == {"error": "tool_not_allowed: fake_read"}
    rt.allowed_names = None

    assert tools_mod.call_tool("fake_active", {}, rt=rt) == {"error": "tool_blocked_in_read_only_mode"}
    assert tools_mod.call_tool("fake_pro", {}, rt=rt) == {"error": "license_required: fake_pro needs PRO (scanner_pro)"}

    result = tools_mod.call_tool("fake_read", {"x": "hi", "limit": 100}, rt=rt)
    assert result == {"echo": "hi", "items": [1], "clamped": {"limit": 5}}

    assert tools_mod.call_tool("fake_boom", {}, rt=rt) == {"error": "internal_error: RuntimeError"}

    # Scope-guarded tool paths: host extracted from args, deny returned.
    guarded = set(tools_mod.SCOPE_GUARDED_TOOLS) | {"fake_read"}
    monkeypatch.setattr(tools_mod, "SCOPE_GUARDED_TOOLS", guarded)
    monkeypatch.setattr(guard, "hosts_of", lambda value: ["denied.test"] if "denied" in value else ["ok.test"])
    denied = tools_mod.call_tool("fake_read", {"url": "denied.test"}, rt=rt)
    assert denied == {"error": "scope_denied", "host": "denied.test"}

    monkeypatch.setattr(guard, "hosts_of", lambda value: [])
    assert tools_mod.call_tool("fake_read", {}, rt=rt) == {"echo": None, "items": [1]}

    # Rate limiter rejection.
    monkeypatch.setattr(guard.LIMITER, "check", lambda name: {"error": "rate_limited", "retry_after": 1})
    assert tools_mod.call_tool("fake_read", {}, rt=rt) == {"error": "rate_limited", "retry_after": 1}
    monkeypatch.setattr(guard.LIMITER, "check", lambda name: None)

    # Non-ok result error extraction and audit failure swallowed.
    assert tools_mod.call_tool("fake_read", {}, rt=rt)["items"] == [1]

    def _bad_audit(*args, **kwargs):
        raise RuntimeError("audit broken")

    monkeypatch.setattr(audit_mod, "write_audit", _bad_audit)
    assert tools_mod.call_tool("fake_read", {}, rt=rt)["items"] == [1]


# ── sys_tools ─────────────────────────────────────────────────────────────────


class _FakeDecoder:
    OP_LABELS = ["b64", "hex"]

    def encode_op(self, op, text):
        return f"enc:{op}:{text}"

    def decode_op(self, op, text):
        return f"dec:{op}:{text}"

    def run_chain(self, operations, text):
        return (f"chain:{text}", [{"op": op} for op in operations])

    def decode_smart(self, text, max_depth):
        return {"value": text, "depth": max_depth}


class _FakeComparer:
    def __init__(self):
        self.result = None

    def compare(self, left, right):
        if self.result is not None:
            return self.result
        return types.SimpleNamespace(lines=[{"kind": "eq"}], stats={"added": 0})


@dataclasses.dataclass
class _SeqReport:
    token_count: int = 0
    tokens: list = dataclasses.field(default_factory=list)
    unique: int = 0


class _FakeSequencer:
    def __init__(self):
        self.tokens = []
        self.text = ""
        self.report = None
        self.exc = None

    def add_tokens_bulk(self, tokens):
        self.tokens = list(tokens)

    def add_from_text(self, text):
        self.text = text

    def analyze(self):
        if self.exc is not None:
            raise self.exc
        if self.report is not None:
            return self.report
        count = len(self.tokens) or len(self.text)
        return _SeqReport(token_count=count, tokens=["a", "b"], unique=count)


def test_sys_json_helpers_and_clamp():
    @dataclasses.dataclass
    class _Item:
        name: str
        count: int

    assert sys_tools._json_safe({"a": _Item("x", 1), "b": (_Item("y", 2),)}) == {
        "a": {"name": "x", "count": 1},
        "b": [{"name": "y", "count": 2}],
    }
    assert sys_tools._json_safe({1, 2}) in ([1, 2], [2, 1])
    assert sys_tools._json_safe(object()).startswith("<object object at")
    assert sys_tools._clamp_int("bad", 1, 8, 8) == 8
    assert sys_tools._clamp_int(99, 1, 8, 8) == 8
    assert sys_tools._clamp_int(0, 1, 8, 8) == 1


def test_sys_decoder_handlers(monkeypatch):
    decoder = _FakeDecoder()
    monkeypatch.setattr(sys_tools, "decoder", decoder)
    assert sys_tools._decoder_operations({}, None) == {
        "items": [{"name": "b64", "label": "b64"}, {"name": "hex", "label": "hex"}],
        "total": 2,
    }
    assert sys_tools._decoder_op({"op": "b64", "text": "hi"}, None) == {"result": "dec:b64:hi"}
    assert sys_tools._decoder_op({"op": "b64", "text": "hi", "direction": "encode"}, None) == {"result": "enc:b64:hi"}
    assert sys_tools._decoder_op({"op": "", "text": "hi"}, None) == {"error": "invalid_arguments: decoder_op"}
    assert sys_tools._decoder_op({"op": "b64", "text": "hi", "direction": "sideways"}, None) == {
        "error": "invalid_arguments: decoder_op"
    }

    monkeypatch.setattr(decoder, "decode_op", lambda op, text: (_ for _ in ()).throw(RuntimeError("bad hex")))
    assert sys_tools._decoder_op({"op": "b64", "text": "zz"}, None) == {"error": "decoder_op_failed"}

    assert sys_tools._decoder_chain({"operations": ["b64"], "text": "hi"}, None) == {
        "result": "chain:hi",
        "steps": [{"op": "b64"}],
    }
    assert sys_tools._decoder_chain({"operations": ["b64", 5], "text": "hi"}, None) == {
        "error": "invalid_arguments: decoder_chain",
        "steps": [],
    }
    assert sys_tools._decoder_chain({"operations": "b64", "text": "hi"}, None) == {
        "error": "invalid_arguments: decoder_chain",
        "steps": [],
    }
    monkeypatch.setattr(decoder, "run_chain", lambda ops, text: (_ for _ in ()).throw(RuntimeError("chain failed")))
    assert sys_tools._decoder_chain({"operations": ["b64"], "text": "hi"}, None) == {
        "error": "decoder_chain_failed",
        "steps": [],
    }

    assert sys_tools._decoder_smart({"text": "hi"}, None) == {"result": {"value": "hi", "depth": 8}}
    assert sys_tools._decoder_smart({"text": "hi", "max_depth": 99}, None) == {"result": {"value": "hi", "depth": 8}}
    assert sys_tools._decoder_smart({"text": 5}, None) == {"error": "invalid_arguments: decoder_smart"}
    monkeypatch.setattr(decoder, "decode_smart", lambda text, depth: (_ for _ in ()).throw(RuntimeError("smart fail")))
    assert sys_tools._decoder_smart({"text": "hi"}, None) == {"error": "decoder_smart_failed"}


def test_sys_comparer_and_sequencer_handlers(monkeypatch):
    comparer = _FakeComparer()
    monkeypatch.setattr(sys_tools, "comparer", comparer)
    assert sys_tools._comparer_diff({"left": "a", "right": "b"}, None) == {
        "stats": {"added": 0},
        "lines": [{"kind": "eq"}],
        "total": 1,
        "truncated": False,
    }
    assert sys_tools._comparer_diff({"left": 1, "right": "b"}, None) == {
        "error": "invalid_arguments: comparer_diff",
        "stats": {},
        "lines": [],
        "total": 0,
    }
    # Non-dataclass result falls back to attributes; long line lists truncate.
    comparer.result = types.SimpleNamespace(
        lines=[{"n": i} for i in range(sys_tools._MAX_DIFF_LINES + 5)], stats={"added": 3}
    )
    truncated = sys_tools._comparer_diff({"left": "a", "right": "b"}, None)
    assert truncated["total"] == sys_tools._MAX_DIFF_LINES + 5
    assert len(truncated["lines"]) == sys_tools._MAX_DIFF_LINES
    assert truncated["truncated"] is True
    assert truncated["stats"] == {"added": 3}

    monkeypatch.setattr(comparer, "compare", lambda left, right: (_ for _ in ()).throw(RuntimeError("diff fail")))
    assert sys_tools._comparer_diff({"left": "a", "right": "b"}, None) == {
        "error": "comparer_diff_failed",
        "stats": {},
        "lines": [],
        "total": 0,
    }

    seq = _FakeSequencer()
    monkeypatch.setattr(sys_tools, "sequencer", types.SimpleNamespace(Sequencer=lambda: seq))
    assert sys_tools._sequencer_analyze({"tokens": ["a", None, "b"]}, None) == {
        "token_count": 2,
        "unique": 2,
        "count": 2,
    }
    assert seq.tokens == ["a", "b"]

    seq2 = _FakeSequencer()
    monkeypatch.setattr(sys_tools, "sequencer", types.SimpleNamespace(Sequencer=lambda: seq2))
    result = sys_tools._sequencer_analyze({"text": "x" * (sys_tools._MAX_SEQUENCER_TEXT + 5)}, None)
    assert result["truncated"] is True
    assert result["count"] == sys_tools._MAX_SEQUENCER_TEXT

    seq3 = _FakeSequencer()
    monkeypatch.setattr(sys_tools, "sequencer", types.SimpleNamespace(Sequencer=lambda: seq3))
    big_tokens = [str(i) for i in range(sys_tools._MAX_TOKENS + 5)]
    result3 = sys_tools._sequencer_analyze({"tokens": big_tokens}, None)
    assert result3["truncated"] is True
    assert len(seq3.tokens) == sys_tools._MAX_TOKENS

    seq4 = _FakeSequencer()
    monkeypatch.setattr(sys_tools, "sequencer", types.SimpleNamespace(Sequencer=lambda: seq4))
    assert sys_tools._sequencer_analyze({"tokens": []}, None)["count"] == 0

    assert sys_tools._sequencer_analyze({"tokens": "bad"}, None) == {
        "error": "invalid_arguments: sequencer_analyze",
        "count": 0,
    }

    seq5 = _FakeSequencer()
    seq5.exc = RuntimeError("seq fail")
    monkeypatch.setattr(sys_tools, "sequencer", types.SimpleNamespace(Sequencer=lambda: seq5))
    assert sys_tools._sequencer_analyze({"tokens": ["a"]}, None) == {
        "error": "sequencer_analyze_failed",
        "count": 0,
    }


def test_sys_license_ai_config_handlers(monkeypatch):
    info = types.SimpleNamespace(valid=True, plan="pro", features=["a", "2"], expires="2027-01-01", error="")
    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: info)
    status = sys_tools._license_status({}, None)
    assert status == {
        "valid": True,
        "plan": "pro",
        "features": ["a", "2"],
        "expires": "2027-01-01",
        "error": None,
    }
    monkeypatch.setattr(
        "pentool.core.license.get_session_license",
        lambda: (_ for _ in ()).throw(RuntimeError("no license")),
    )
    assert sys_tools._license_status({}, None) == {
        "valid": False,
        "plan": "free",
        "features": [],
        "expires": None,
        "error": "license_unavailable",
    }

    class _Gateway:
        def __init__(self):
            self.state_value = {"ready": True}

        def state(self):
            if isinstance(self.state_value, Exception):
                raise self.state_value
            return self.state_value

    gateway = _Gateway()
    monkeypatch.setattr("pentool.services.ai.gateway.get_gateway", lambda: gateway)
    assert sys_tools._ai_status({}, None) == {"ready": True}
    gateway.state_value = "not-a-dict"
    assert sys_tools._ai_status({}, None) == {"error": "ai_unavailable"}
    gateway.state_value = RuntimeError("gateway down")
    assert sys_tools._ai_status({}, None) == {"error": "ai_unavailable"}

    cfg = types.SimpleNamespace(
        proxy_host="127.0.0.1",
        proxy_port=8080,
        theme="dark",
        log_level="INFO",
        oast_token="supersecret",  # not in SAFE_KEYS anyway
        scope=["a.test", "token=abc", None],
        ui_opacity=0.5,
        terminal_opacity="bad secret",
    )
    monkeypatch.setattr("pentool.core.config.get_config", lambda: cfg)
    assert sys_tools._config_get({"keys": ["proxy_host", "proxy_host"]}, None) == {
        "settings": {"proxy_host": "127.0.0.1"}
    }
    assert sys_tools._config_get({"keys": ["not_allowed"]}, None) == {
        "error": "config_key_not_allowed: not_allowed",
        "settings": {},
    }
    assert sys_tools._config_get({"keys": "bad"}, None) == {
        "error": "invalid_arguments: config_get",
        "settings": {},
    }
    settings = sys_tools._config_get({"keys": ["scope", "ui_opacity", "terminal_opacity", "proxy_port"]}, None)
    assert settings == {"settings": {"scope": ["a.test", None], "ui_opacity": 0.5, "proxy_port": 8080}}
    all_settings = sys_tools._config_get({}, None)["settings"]
    assert all_settings["theme"] == "dark"
    assert all_settings["proxy_port"] == 8080
    assert "proxy_host" in all_settings

    monkeypatch.setattr("pentool.core.config.get_config", lambda: (_ for _ in ()).throw(RuntimeError("cfg fail")))
    assert sys_tools._config_get({}, None) == {"error": "config_unavailable", "settings": {}}


def test_sys_plugins_ast_scan(monkeypatch, tmp_path):
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "_private.py").write_text("class BasePlugin: pass\n", encoding="utf-8")
    (plugin_dir / "good.py").write_text(
        "from x import BasePlugin\nclass MyPlugin(BasePlugin):\n    name = 'GoodPlugin'\n    version: str = '1.2.3'\n",
        encoding="utf-8",
    )
    (plugin_dir / "annotated.py").write_text(
        "class BaseScanner:\n    pass\nclass S(BaseScanner):\n    name: str\n    version = '2.0'\n",
        encoding="utf-8",
    )
    (plugin_dir / "noclass.py").write_text("name = 'x'\n", encoding="utf-8")
    (plugin_dir / "broken.py").write_text("class (:\n", encoding="utf-8")
    (plugin_dir / "attrbase.py").write_text(
        "import mod\nclass P(mod.BasePlugin):\n    name = 'AttrPlugin'\n", encoding="utf-8"
    )

    metas = sys_tools._scan_plugin_dirs(types.SimpleNamespace(USER_PLUGINS_DIR=str(plugin_dir), __file__=None))
    by_name = {item["name"]: item for item in metas}
    assert by_name["GoodPlugin"]["version"] == "1.2.3"
    assert by_name["annotated"]["version"] == "2.0"
    assert by_name["AttrPlugin"]["version"] == "?"
    assert "noclass" not in by_name
    assert "broken" not in by_name

    class _PM:
        USER_PLUGINS_DIR = str(plugin_dir)
        __file__ = None

    monkeypatch.setattr("pentool.core.plugin_manager.USER_PLUGINS_DIR", str(plugin_dir), raising=False)
    monkeypatch.setattr("pentool.core.plugin_manager.__file__", str(tmp_path / "core" / "plugin_manager.py"))
    monkeypatch.setattr("pentool.core.plugin_manager.get_plugin_manager", lambda: None, raising=False)
    monkeypatch.setattr("pentool.core.plugin_manager._plugin_manager", None, raising=False)
    listed = sys_tools._plugins_list({}, None)
    assert listed["total"] == len(metas)

    class _Meta:
        name = "FromManager"
        version = "9"
        path = "/p.py"

    class _Manager:
        def __init__(self):
            self.items = [_Meta(), types.SimpleNamespace(name="", version="?", path="")]

        def get_meta(self):
            return self.items

    monkeypatch.setattr("pentool.core.plugin_manager.get_plugin_manager", lambda: _Manager(), raising=False)
    manager_listed = sys_tools._plugins_list({}, None)
    assert manager_listed == {"items": [{"name": "FromManager", "version": "9", "path": "/p.py"}], "total": 1}

    monkeypatch.setattr(
        "pentool.core.plugin_manager.get_plugin_manager", lambda: (_ for _ in ()).throw(RuntimeError("pm"))
    )
    assert sys_tools._plugins_list({}, None) == {"items": [], "error": "plugins_unavailable"}


# ── server.py ─────────────────────────────────────────────────────────────────


def test_server_result_helpers_and_handle(monkeypatch):
    assert server._result(1, {"a": 1}) == {"jsonrpc": "2.0", "id": 1, "result": {"a": 1}}
    assert server._error(1, -32601, "x") == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32601, "message": "x"},
    }
    assert server._tool_error("bad") == {"content": [{"type": "text", "text": "bad"}], "isError": True}

    small = server._text_result({"a": 1})
    assert small["isError"] is False
    assert json.loads(small["content"][0]["text"]) == {"a": 1}
    assert small["structuredContent"] == {"a": 1}

    huge_text = server._text_result({"text": "x" * (server.MAX_TEXT + 10)})
    assert len(huge_text["content"][0]["text"]) == server.MAX_TEXT
    assert huge_text["structuredContent"]["text"].startswith("x" * 10)

    huge_struct = server._text_result({"text": "x" * (server.MAX_STRUCTURED + 10)})
    assert huge_struct["structuredContent"]["truncated"] is True
    assert len(huge_struct["structuredContent"]["preview"]) == server.MAX_TEXT

    class _RT:
        allowlist = None

        def allowed(self, name):
            return self.allowlist is None or name in self.allowlist

    rt = _RT()
    discover = server._handle(
        {"id": 1, "method": "server/discover", "params": {"_meta": {"protocolVersion": "v9"}}}, rt
    )
    assert discover["result"]["protocolVersion"] == "v9"
    assert discover["result"]["serverInfo"] == dict(server.SERVER_INFO)
    discover_default = server._handle({"id": 2, "method": "server/discover"}, rt)
    assert discover_default["result"]["protocolVersion"] == server.MODERN_PROTOCOL
    assert server._handle({"method": "server/discover"}, rt) is None

    init = server._handle({"id": 3, "method": "initialize"}, rt)
    assert init["result"]["protocolVersion"] == server.LEGACY_PROTOCOL
    assert server._handle({"method": "initialize"}, rt) is None
    assert server._handle({"id": 4, "method": "notifications/initialized"}, rt) is None
    assert server._handle({"id": 5, "method": "notifications/cancelled"}, rt) is None

    listing = server._handle({"id": 6, "method": "tools/list"}, rt)
    assert any(tool["name"] == "proxy_status" for tool in listing["result"]["tools"])
    rt.allowlist = ["proxy_status"]
    narrowed = server._handle({"id": 7, "method": "tools/list"}, rt)
    assert [t["name"] for t in narrowed["result"]["tools"]] == ["proxy_status"]
    assert server._handle({"method": "tools/list"}, rt) is None

    missing_name = server._handle({"id": 8, "method": "tools/call", "params": {}}, rt)
    assert missing_name["result"] == server._tool_error("missing_tool_name")
    assert server._handle({"method": "tools/call", "params": {}}, rt) is None

    monkeypatch.setattr(server, "call_tool", lambda name, arguments, rt=None: {"error": "boom"})
    errored = server._handle({"id": 9, "method": "tools/call", "params": {"name": "x"}}, rt)
    assert errored["result"] == server._tool_error("boom")

    monkeypatch.setattr(server, "call_tool", lambda name, arguments, rt=None: {"ok": True})
    ok = server._handle({"id": 10, "method": "tools/call", "params": {"name": "x"}}, rt)
    assert ok["result"]["isError"] is False
    assert server._handle({"method": "tools/call", "params": {"name": "x"}}, rt) is None

    assert server._handle({"method": "unknown/notification"}, rt) is None
    unknown = server._handle({"id": 11, "method": "unknown/method"}, rt)
    assert unknown == {
        "jsonrpc": "2.0",
        "id": 11,
        "error": {"code": -32601, "message": "Method not found"},
    }


def test_server_serve_loop_handles_bad_and_good_lines(monkeypatch):
    monkeypatch.setattr(runtime_mod.Runtime, "_load_cfg", staticmethod(lambda: None))
    lines = [
        "\n",
        "not-json\n",
        "[1, 2]\n",
        json.dumps({"id": 1, "method": "initialize"}) + "\n",
        json.dumps({"method": "notifications/initialized"}) + "\n",
        json.dumps({"id": 2, "method": "tools/call", "params": {"name": "x"}}) + "\n",
        json.dumps({"id": 3, "method": "tools/call", "params": {"name": "x"}}) + "\n",
    ]
    stdin = io.StringIO("".join(lines))
    stdout = io.StringIO()
    calls = {"n": 0}

    def _call_tool(name, arguments, rt=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("handler crashed")
        return {"ok": True}

    monkeypatch.setattr(server, "call_tool", _call_tool)
    server.serve(stdin=stdin, stdout=stdout)
    out_lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
    # parse error, invalid request, initialize, internal error, success
    assert out_lines[0]["error"]["code"] == -32700
    assert out_lines[1]["error"]["code"] == -32600
    assert out_lines[2]["id"] == 1
    assert out_lines[3]["id"] == 2
    assert out_lines[3]["error"]["code"] == -32603
    assert out_lines[4]["id"] == 3
    assert out_lines[4]["result"]["isError"] is False
    assert len(out_lines) == 5
