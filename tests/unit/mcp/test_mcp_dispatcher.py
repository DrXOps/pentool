"""Narrow pipeline tests for ``pentool.mcp.tools.call_tool``.

Each test exercises one gate of the dispatch pipeline (unknown tool, read-only,
PRO licence, masking, audit, scope guard) with a fake handler registered by
monkeypatch. No `tmp_path`: the scratch directory is a plain folder next to this
file, created on demand and cleaned up afterwards.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from pentool.mcp import tools
from pentool.mcp.runtime import Runtime, RuntimeConfig

_TMP = Path(__file__).parent / "_tmp"


@pytest.fixture
def scratch():
    """A plain scratch directory (no pytest tmp_path) removed after the test."""
    _TMP.mkdir(parents=True, exist_ok=True)
    yield _TMP
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture
def runtime():
    """A runtime with an empty scope and no database (fail-closed scope guard)."""
    cfg = SimpleNamespace(scope=[], db_path=None, request_timeout=30, verify_ssl=True)
    rt = Runtime(RuntimeConfig(read_only=True), cfg=cfg)
    yield rt
    rt.shutdown()


def _fake_tool(name: str) -> dict:
    return {
        "name": name,
        "description": "fake test tool",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    }


def _register(monkeypatch, name: str, handler) -> None:
    """Register *name* in the dispatcher's tables (handler + descriptor)."""
    handlers = dict(tools._HANDLERS)
    handlers[name] = handler
    monkeypatch.setattr(tools, "_HANDLERS", handlers)
    descriptors = [*tools.TOOLS, _fake_tool(name)]
    monkeypatch.setattr(tools, "TOOLS", descriptors)


def test_unknown_tool_is_reported(runtime):
    result = tools.call_tool("definitely_not_a_tool", {}, rt=runtime)
    assert "unknown_tool" in str(result.get("error", ""))


def test_active_tool_is_blocked_in_read_only_mode(monkeypatch, runtime):
    name = "fake_active_tool"
    _register(monkeypatch, name, lambda args, rt: {"ok": 1})
    monkeypatch.setattr(tools, "ACTIVE_TOOL_NAMES", {*tools.ACTIVE_TOOL_NAMES, name})
    result = tools.call_tool(name, {}, rt=runtime)
    assert result == {"error": "tool_blocked_in_read_only_mode"}


def test_pro_tool_requires_a_licence(monkeypatch, runtime):
    # The shared conftest pins the session licence to "free" for every test.
    name = "fake_pro_tool"
    _register(monkeypatch, name, lambda args, rt: {"ok": 1})
    monkeypatch.setattr(tools, "_PRO_FEATURES", {**tools._PRO_FEATURES, name: "scanner_pro"})
    result = tools.call_tool(name, {}, rt=runtime)
    assert "license_required" in str(result.get("error", ""))


def test_handler_output_is_masked(monkeypatch, runtime):
    name = "fake_masking_tool"
    _register(monkeypatch, name, lambda args, rt: {"password": "hunter2"})  # pragma: allowlist secret
    result = tools.call_tool(name, {}, rt=runtime)
    assert result["password"] == "***"
    assert "hunter2" not in json.dumps(result)


def test_call_writes_one_audit_line(monkeypatch, runtime, scratch):
    audit_file = scratch / "audit.jsonl"
    monkeypatch.setenv("PENTOOL_MCP_AUDIT_PATH", str(audit_file))
    name = "fake_audited_tool"
    _register(monkeypatch, name, lambda args, rt: {"ok": 1})

    result = tools.call_tool(name, {"value": "x"}, rt=runtime)
    assert result == {"ok": 1}

    lines = [ln for ln in audit_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["tool"] == name
    assert record["ok"] is True


def test_scope_guard_denies_out_of_scope_target(monkeypatch, runtime):
    name = "fake_scoped_tool"
    called: list[dict] = []

    def handler(args, rt):
        called.append(args)
        return {"ok": 1}

    _register(monkeypatch, name, handler)
    monkeypatch.setattr(tools, "SCOPE_GUARDED_TOOLS", {*tools.SCOPE_GUARDED_TOOLS, name})

    result = tools.call_tool(name, {"target": "https://example.com"}, rt=runtime)
    assert result["error"] == "scope_denied"
    assert called == [], "the scope guard must run before the handler"
