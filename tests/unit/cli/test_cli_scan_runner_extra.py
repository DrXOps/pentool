"""Unit tests: cli/scan_runner.py and the `mcp serve` CLI command with fakes.

No subprocesses or network: scanner/spider/service/config/licence are replaced
with in-memory doubles and the MCP server entry point is patched out.
"""

from __future__ import annotations

import types

import pytest
from click.testing import CliRunner

from pentool.cli import scan_runner
from pentool.cli.main import cli
from pentool.cli.scan_runner import ScanRunner


class _FakeScannerApi:
    def __init__(self, db_path=None):
        self.db_path = db_path
        self.reports = []

    async def generate_report(self, path, fmt):
        self.reports.append((path, fmt))


class _FakeScanService:
    instances: list = []
    findings = []
    fail = None
    emit_events = False

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.config = None
        type(self).instances.append(self)

    async def run(self, config):
        self.config = config
        if type(self).fail is not None:
            raise type(self).fail
        if self.kwargs.get("on_log"):
            self.kwargs["on_log"]("scan log line")
        if type(self).emit_events:
            from pentool.core.events import FindingDiscovered, ScanProgressEvent

            for finding in type(self).findings:
                self.kwargs["event_bus"].emit(FindingDiscovered(finding=finding))
            self.kwargs["event_bus"].emit(ScanProgressEvent(done=1, total=2))
            self.kwargs["event_bus"].emit(ScanProgressEvent(done=1, total=0))
            # Event without a finding object is ignored by the CLI subscriber.
            self.kwargs["event_bus"].emit(FindingDiscovered(finding=None))
        return list(type(self).findings)


@pytest.fixture
def scan_env(monkeypatch):
    _FakeScanService.instances = []
    _FakeScanService.findings = []
    _FakeScanService.fail = None
    _FakeScanService.emit_events = False
    calls = {"license": 0, "spider": [], "lightpanda": True, "api": None}

    class _Licensed:
        def has_feature(self, feature):
            return feature == "scanner_pro"

    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: _Licensed())
    monkeypatch.setattr(scan_runner, "_import_scanner_api", lambda: _eventually_api(calls))
    monkeypatch.setattr("pentool.core.config.get_config", lambda: types.SimpleNamespace(db_path="proj.db"))
    monkeypatch.setattr("pentool.services.scan_service.ScanConfig", _FakeConfig)
    monkeypatch.setattr("pentool.services.scan_service.ScanService", _FakeScanService)
    monkeypatch.setattr("pentool.utils.lightpanda.is_lightpanda_available", lambda: calls["lightpanda"])

    class _FakeSpider:
        @classmethod
        def from_params(cls, **kwargs):
            calls["spider"].append(kwargs)
            return types.SimpleNamespace(source="spider")

    monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", _FakeSpider)
    return calls


class _FakeConfig:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _eventually_api(calls):
    api = _FakeScannerApi(db_path="proj.db")
    calls["api"] = api
    return lambda db_path=None: api


def test_resolve_format_all_branches():
    assert ScanRunner(["u"], output="x.json", report_format="auto")._resolve_format() == "json"
    assert ScanRunner(["u"], output="x.CSV", report_format="auto")._resolve_format() == "csv"
    assert ScanRunner(["u"], output="x.html", report_format="auto")._resolve_format() == "html"
    assert ScanRunner(["u"], output="x.txt", report_format="auto")._resolve_format() == "json"
    assert ScanRunner(["u"], output=None, report_format="auto")._resolve_format() == "json"
    assert ScanRunner(["u"], output="x.html", report_format="html")._resolve_format() == "html"


def test_runner_unlicensed_and_license_check_failure(monkeypatch, capsys):
    class _NoFeature:
        def has_feature(self, feature):
            return False

    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: _NoFeature())
    code = ScanRunner(["https://a.test"]).run()
    out = capsys.readouterr()
    assert code == 1
    assert "Scanner is a PRO feature" in out.err
    assert "pentool license trial" in out.err

    monkeypatch.setattr(
        "pentool.core.license.get_session_license",
        lambda: (_ for _ in ()).throw(RuntimeError("license check crashed")),
    )
    code2 = ScanRunner(["https://a.test"]).run()
    out2 = capsys.readouterr()
    assert code2 == 1
    assert "Scanner is a PRO feature" in out2.err


def test_runner_reports_license_error_once(monkeypatch, capsys):
    class _License:
        def has_feature(self, feature):
            return feature == "scanner_pro"

    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: _License())
    monkeypatch.setattr(scan_runner, "_import_scanner_api", lambda: (_ for _ in ()).throw(SystemExit(1)))
    with pytest.raises(SystemExit):
        ScanRunner(["https://a.test"]).run()
    out = capsys.readouterr()
    assert "[scan] Starting scan" not in out.out


def test_runner_full_scan_no_crawl_with_events_and_report(scan_env, capsys):
    _FakeScanService.findings = [
        types.SimpleNamespace(severity="high", name="XSS", url="https://a.test/?q=1"),
        types.SimpleNamespace(severity="low", name="Info", url="https://a.test/"),
    ]
    _FakeScanService.emit_events = True
    runner = ScanRunner(
        ["https://a.test"],
        check_names=["xss"],
        concurrency=3,
        delay=0.5,
        max_rps=4.0,
        use_ai=True,
        output="/tmp/report.json",
        crawl=False,
    )
    code = runner.run()
    out = capsys.readouterr().out
    assert code == 0
    assert "[scan] Skipping crawl" in out
    assert "[scan] Active scan on 1 target(s) checks=['xss'] threads=3 delay=0.5s max_rps=4.0 use_ai=True" in out
    assert "  scan log line" in out
    assert "  [HIGH] XSS — https://a.test/?q=1" in out
    assert "  [LOW] Info — https://a.test/" in out
    assert "Progress: 1/2" in out
    assert "Found 2 finding(s)." in out
    assert "[scan] Report saved: /tmp/report.json" in out
    assert scan_env["api"].reports == [("/tmp/report.json", "json")]

    service = _FakeScanService.instances[0]
    cfg = service.config.kwargs
    assert cfg["targets"] == ["https://a.test"]
    assert cfg["check_names"] == ["xss"]
    assert cfg["threads"] == 3
    assert cfg["delay_sec"] == 0.5
    assert cfg["max_rps"] == 4.0
    assert cfg["max_depth"] == 3
    assert cfg["max_pages"] == 100
    assert cfg["db_path"] == "proj.db"
    assert cfg["resume"] is True
    assert cfg["use_ai"] is True
    assert service.kwargs["spider_api"] is None


def test_runner_crawl_uses_lightpanda_and_custom_callback(scan_env, capsys):
    seen = []
    _FakeScanService.findings = [types.SimpleNamespace(severity="medium", name="SQLi", url="https://a.test/")]
    _FakeScanService.emit_events = True
    runner = ScanRunner(
        ["https://a.test", "https://b.test"],
        crawl=True,
        crawl_depth=2,
        max_pages=25,
        on_finding=lambda f: seen.append(f.name),
    )
    code = runner.run()
    out = capsys.readouterr().out
    assert code == 0
    assert scan_env["spider"] == [{"max_depth": 2, "max_pages": 25, "js_render": True}]
    assert "[scan] Crawling 2 target(s) js_render=True depth=2 max_pages=25..." in out
    assert seen == ["SQLi"]
    assert "[MEDIUM] SQLi" not in out  # custom callback replaces the CLI echo
    service = _FakeScanService.instances[0]
    assert service.config.kwargs["resume"] is False
    assert service.kwargs["spider_api"].source == "spider"
    assert "[scan] Report saved" not in out


def test_runner_crawl_without_lightpanda(scan_env, capsys):
    scan_env["lightpanda"] = False
    code = ScanRunner(["https://a.test"], crawl=True).run()
    out = capsys.readouterr().out
    assert code == 0
    assert scan_env["spider"] == [{"max_depth": 3, "max_pages": 100, "js_render": False}]
    assert "js_render=False" in out


def test_runner_service_failure_returns_one(scan_env, capsys):
    _FakeScanService.fail = RuntimeError("scan exploded")
    code = ScanRunner(["https://a.test"]).run()
    out = capsys.readouterr().err
    assert code == 1
    assert "[scan] Scan failed: scan exploded" in out


def test_runner_outer_failure_returns_one(scan_env, monkeypatch, capsys):
    def _bad_asyncio_run(coro):
        coro.close()
        raise RuntimeError("loop failed")

    monkeypatch.setattr(scan_runner.asyncio, "run", _bad_asyncio_run)
    code = ScanRunner(["https://a.test"]).run()
    out = capsys.readouterr().err
    assert code == 1
    assert "[scan] Scan failed: loop failed" in out


# ── `pentool mcp serve` CLI ───────────────────────────────────────────────────


@pytest.fixture
def serve_patch(monkeypatch):
    from pentool.mcp import tools as mcp_tools

    served = []

    def _serve(**kwargs):
        served.append(kwargs)

    monkeypatch.setattr("pentool.mcp.server.serve", _serve)
    return served, [t["name"] for t in mcp_tools.TOOLS]


def test_mcp_serve_defaults_read_only(serve_patch):
    served, names = serve_patch
    r = CliRunner().invoke(cli, ["mcp", "serve"])
    assert r.exit_code == 0, r.output
    assert served == [
        {
            "db_path": None,
            "read_only": True,
            "allow_active": False,
            "unsafe_any_host": False,
            "allowlist": None,
            "export_dir": None,
        }
    ]
    assert f"mcp: mode=read-only tools={len(names)} scope=guarded" in r.output


def test_mcp_serve_project_db_alias_and_export_dir(serve_patch):
    served, _ = serve_patch
    r = CliRunner().invoke(cli, ["mcp", "serve", "--project", "proj.db", "--export-dir", "/tmp/out"])
    assert r.exit_code == 0, r.output
    assert served[0]["db_path"] == "proj.db"
    assert served[0]["export_dir"] == "/tmp/out"

    r2 = CliRunner().invoke(cli, ["mcp", "serve", "--project", "proj.db", "--db", "override.db"])
    assert r2.exit_code == 0, r2.output
    assert served[1]["db_path"] == "override.db"


def test_mcp_serve_active_modes_and_conflicting_flags(serve_patch):
    served, _ = serve_patch
    r = CliRunner().invoke(cli, ["mcp", "serve", "--allow-active", "--unsafe-any-host"])
    assert r.exit_code == 0, r.output
    assert served[0]["read_only"] is False
    assert served[0]["allow_active"] is True
    assert served[0]["unsafe_any_host"] is True
    assert "mcp: mode=active" in r.output
    assert "scope=unsafe-any-host" in r.output

    r2 = CliRunner().invoke(cli, ["mcp", "serve", "--no-read-only"])
    assert r2.exit_code == 0, r2.output
    assert served[1]["read_only"] is False
    assert served[1]["allow_active"] is False
    assert "mcp: mode=active" in r2.output

    r3 = CliRunner().invoke(cli, ["mcp", "serve", "--read-only", "--allow-active"])
    assert r3.exit_code == 0, r3.output
    assert served[2]["read_only"] is True
    assert served[2]["allow_active"] is False
    assert "staying read-only" in r3.output
    assert "mcp: mode=read-only" in r3.output


def test_mcp_serve_tool_allowlist_and_unknown_tools(serve_patch):
    served, names = serve_patch
    first, second = names[0], names[1]
    r = CliRunner().invoke(cli, ["mcp", "serve", "--tool", f" {first}, {second} ", "--tool", f"{second},"])
    assert r.exit_code == 0, r.output
    assert served == [
        {
            "db_path": None,
            "read_only": True,
            "allow_active": False,
            "unsafe_any_host": False,
            "allowlist": [first, second],
            "export_dir": None,
        }
    ]
    assert f"mcp: mode=read-only tools=2/{len(names)} ({first},{second}) scope=guarded" in r.output

    r2 = CliRunner().invoke(cli, ["mcp", "serve", "--tool", "nope_tool,bad"])
    assert r2.exit_code == 2
    assert "unknown tool(s): nope_tool, bad" in r2.output
    assert len(served) == 1
