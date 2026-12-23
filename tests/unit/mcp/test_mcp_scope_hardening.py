"""Scope-hardening tests for the Agent MCP dispatcher and guard.

Every host-bearing argument of a scope-guarded tool must be checked, not just
the first one. No `tmp_path` (the sandbox lacks it): the scratch directory is a
plain folder next to this file, created on demand and cleaned up afterwards.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from pentool.mcp import guard, tools
from pentool.mcp.runtime import Runtime, RuntimeConfig

_TMP = Path(__file__).parent / "_tmp"


@pytest.fixture
def scratch():
    _TMP.mkdir(parents=True, exist_ok=True)
    yield _TMP
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture
def runtime(monkeypatch, scratch):
    """An active runtime with a one-host scope; DNS resolution is stubbed offline."""
    import pentool.mcp.runtime as runtime_mod

    monkeypatch.setattr(runtime_mod.guard, "check_target_ips", lambda host, resolver=None: None)
    monkeypatch.setenv("PENTOOL_MCP_AUDIT_PATH", str(scratch / "audit.jsonl"))
    guard.LIMITER.reset()
    cfg = SimpleNamespace(scope=["allowed.example"], db_path=None, request_timeout=30, verify_ssl=True)
    rt = Runtime(
        RuntimeConfig(db_path=None, read_only=False, allow_active=True, unsafe_any_host=False),
        cfg=cfg,
    )
    yield rt
    rt.shutdown()
    guard.LIMITER.reset()


# --- hosts_of --------------------------------------------------------------


def test_hosts_of_raw_request_returns_every_host_header():
    raw = "GET /x HTTP/1.1\r\nHost: a.example\r\nHost: b.example\r\n\r\n"
    assert guard.hosts_of(raw) == ["a.example", "b.example"]
    assert guard.host_of(raw) == "a.example"


def test_hosts_of_absolute_form_plus_host_header():
    raw = "GET http://c.example/x HTTP/1.1\r\nHost: d.example\r\n"
    hosts = guard.hosts_of(raw)
    assert "c.example" in hosts and "d.example" in hosts
    assert hosts == ["c.example", "d.example"]


def test_hosts_of_url_normalised():
    assert guard.hosts_of("https://Example.COM:8443/x") == ["example.com"]
    assert guard.hosts_of("") == []


# --- dispatcher scope hardening -------------------------------------------


def _patch_handler(monkeypatch, name: str, handler) -> None:
    handlers = dict(tools._HANDLERS)
    handlers[name] = handler
    monkeypatch.setattr(tools, "_HANDLERS", handlers)


def test_proxy_intercept_forward_checks_modified_raw_host(monkeypatch, runtime):
    _patch_handler(monkeypatch, "proxy_intercept_forward", lambda a, rt: {"forwarded": True})
    assert "proxy_intercept_forward" in tools.SCOPE_GUARDED_TOOLS

    result = tools.call_tool(
        "proxy_intercept_forward",
        {
            "req_id": "1",
            "url": "https://allowed.example/x",
            "modified_raw": "GET / HTTP/1.1\r\nHost: evil.example\r\n\r\n",
        },
        rt=runtime,
    )
    assert result["error"] == "scope_denied"
    assert result["host"] == "evil.example"


def test_proxy_intercept_forward_allows_single_in_scope_host(monkeypatch, runtime):
    _patch_handler(monkeypatch, "proxy_intercept_forward", lambda a, rt: {"forwarded": True})

    result = tools.call_tool(
        "proxy_intercept_forward",
        {"req_id": "1", "url": "https://allowed.example/x"},
        rt=runtime,
    )
    assert result == {"forwarded": True}


def test_intruder_start_checks_template_host(monkeypatch, runtime):
    monkeypatch.setattr(tools, "_license_allows_feature", lambda feature: True)
    _patch_handler(monkeypatch, "intruder_start", lambda a, rt: {"id": "attack-1"})

    result = tools.call_tool(
        "intruder_start",
        {
            "target": "https://allowed.example/",
            "template": "GET / HTTP/1.1\r\nHost: evil.example\r\n\r\n",
            "attack_type": "sniper",
            "payload_sets": [["a"]],
        },
        rt=runtime,
    )
    assert result["error"] == "scope_denied"
    assert result["host"] == "evil.example"


def test_scope_guarded_tool_without_any_host_is_bad_target(monkeypatch, runtime):
    monkeypatch.setattr(tools, "_license_allows_feature", lambda feature: True)
    _patch_handler(monkeypatch, "intruder_start", lambda a, rt: {"id": "attack-1"})

    result = tools.call_tool("intruder_start", {"attack_type": "sniper"}, rt=runtime)
    assert result == {"error": "bad_target", "tool": "intruder_start"}


# --- legacy DB error is generic -------------------------------------------


def test_db_error_is_generic_and_does_not_leak_exception():
    result = tools._db_error(ValueError("secret"))
    assert result["error"] == "database_error"
    assert result["items"] == []
    assert result["total"] == 0
    assert "secret" not in str(result)
