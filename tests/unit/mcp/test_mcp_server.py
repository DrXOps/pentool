"""Unit tests for the stdio MCP server (pentool.mcp.server)."""

from __future__ import annotations

import io
import json
import sqlite3

import pytest

from pentool.core.license import LicenseInfo
from pentool.mcp.runtime import Runtime
from pentool.mcp.server import serve
from pentool.mcp.tools import TOOLS, call_tool

_PRO = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])


@pytest.fixture(autouse=True)
def _pro_license(monkeypatch):
    import pentool.core.license as lic

    monkeypatch.setattr(lic, "get_session_license", lambda: _PRO)
    # Keep the server's default DB lookup independent of the runner's real config:
    # an earlier test may have created ~/.config/pentool with a db_path.
    monkeypatch.setattr(Runtime, "_load_cfg", staticmethod(lambda: None))


def _run(*messages: dict) -> list[dict]:
    stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
    stdout = io.StringIO()
    serve(stdin=stdin, stdout=stdout)
    lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


def test_server_discover():
    (resp,) = _run({"jsonrpc": "2.0", "id": 1, "method": "server/discover"})
    result = resp["result"]
    assert result["resultType"] == "complete"
    assert result["protocolVersion"] == "2026-07-28"
    assert result["serverInfo"] == {"name": "pentool", "version": "0.6.3"}
    assert result["capabilities"] == {"tools": {}}


def test_server_discover_echoes_meta_version():
    (resp,) = _run(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "server/discover",
            "params": {"_meta": {"protocolVersion": "2026-01-01"}},
        }
    )
    assert resp["result"]["protocolVersion"] == "2026-01-01"
    assert resp["result"]["resultType"] == "complete"


def test_legacy_initialize_and_initialized_notification():
    responses = _run(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert len(responses) == 1
    result = responses[0]["result"]
    assert result["protocolVersion"] == "2024-11-05"
    assert result["capabilities"] == {"tools": {}}
    assert result["serverInfo"]["name"] == "pentool"


def test_tools_list_has_three_tools_with_schemas():
    (resp,) = _run({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = resp["result"]["tools"]
    names = [t["name"] for t in tools]
    # The legacy three are still there; the registry grew the list, it did not replace them.
    assert {"scan_status", "findings_list", "proxy_history"} <= set(names)
    assert len(names) == len(set(names)), "tool names must be unique"
    assert names == [t["name"] for t in TOOLS]
    for tool in tools:
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"
        assert isinstance(tool["inputSchema"]["properties"], dict)


def test_tools_list_matches_descriptor_list():
    (resp,) = _run({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert resp["result"]["tools"] == TOOLS


def test_tools_call_unknown_tool_is_error():
    (resp,) = _run(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "definitely_not_a_tool", "arguments": {}},
        }
    )
    result = resp["result"]
    assert result["isError"] is True
    assert "content" in result


def test_tools_call_without_db_reports_not_configured():
    (resp,) = _run(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "findings_list", "arguments": {}},
        }
    )
    result = resp["result"]
    # A result carrying an "error" key is an MCP tool error even when it has items.
    assert result["isError"] is True
    assert result["content"][0]["type"] == "text"
    assert "error" in result["content"][0]["text"] or "not_configured" in result["content"][0]["text"]


def test_unknown_method_returns_minus_32601():
    (resp,) = _run({"jsonrpc": "2.0", "id": 9, "method": "nope/nope"})
    assert resp["error"]["code"] == -32601
    assert resp["error"]["message"] == "Method not found"
    assert resp["id"] == 9


def test_unknown_notification_is_ignored():
    assert _run({"jsonrpc": "2.0", "method": "nope/nope"}) == []


def test_parse_error_returns_minus_32700():
    stdout = io.StringIO()
    serve(stdin=io.StringIO("not json at all\n"), stdout=stdout)
    lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["error"]["code"] == -32700


def test_stdout_contains_only_json_lines():
    stdout = io.StringIO()
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "server/discover"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        + "\n"
    )
    serve(stdin=stdin, stdout=stdout)
    raw_lines = stdout.getvalue().splitlines()
    assert len(raw_lines) == 2
    for line in raw_lines:
        parsed = json.loads(line)  # raises if any non-JSON log text leaked
        assert parsed["jsonrpc"] == "2.0"


# ── read-only tools against a real (temporary) database ──────────────────────


def _make_db(path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE vulnerabilities (
            id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER,
            scan_tab_uid TEXT, scan_session_id TEXT, type TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '', severity TEXT NOT NULL DEFAULT 'info',
            host TEXT NOT NULL, url TEXT NOT NULL, parameter TEXT, payload TEXT,
            evidence TEXT, description TEXT, cwe TEXT, remediation TEXT,
            mitre_attack TEXT, request_raw TEXT, response_raw TEXT,
            false_positive INTEGER NOT NULL DEFAULT 0,
            timestamp TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp REAL NOT NULL,
            host TEXT NOT NULL DEFAULT '', method TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL DEFAULT '', has_params INTEGER NOT NULL DEFAULT 0,
            edited INTEGER NOT NULL DEFAULT 0, status_code INTEGER, length INTEGER,
            mime_type TEXT, extension TEXT, is_websocket INTEGER NOT NULL DEFAULT 0,
            request_headers TEXT, response_headers TEXT, request_body TEXT,
            response_body TEXT, request_body_ref TEXT, response_body_ref TEXT,
            comment TEXT DEFAULT '', tags TEXT DEFAULT '', color TEXT DEFAULT ''
        );
        CREATE TABLE scanner_tabs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tab_uid TEXT NOT NULL DEFAULT '',
            tab_name TEXT NOT NULL DEFAULT 'Scan', target_url TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """
    )
    conn.execute(
        "INSERT INTO vulnerabilities (type, name, severity, host, url, evidence) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("xss", "Reflected XSS", "high", "example.com", "https://example.com/", "A" * 900),
    )
    conn.execute(
        "INSERT INTO requests (timestamp, host, method, url, status_code, length) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (1700000000.0, "example.com", "GET", "https://example.com/", 200, 1234),
    )
    conn.execute(
        "INSERT INTO scanner_tabs (tab_uid, tab_name, target_url) VALUES (?, ?, ?)",
        ("uid-1", "Scan", "https://example.com/"),
    )
    conn.commit()
    conn.close()


def test_findings_list_masks_and_truncates(tmp_path):
    db = tmp_path / "project.db"
    _make_db(db)
    result = call_tool("findings_list", {"severity": "high"}, str(db), True)
    assert result["total"] == 1
    item = result["items"][0]
    assert item["severity"] == "high"
    assert len(item["evidence"]) == 500
    assert item["truncated"] is True
    # filters exclude non-matching rows
    assert call_tool("findings_list", {"severity": "low"}, str(db), True)["total"] == 0


def test_proxy_history_filters_and_masks_headers(tmp_path):
    db = tmp_path / "project.db"
    _make_db(db)
    result = call_tool("proxy_history", {"host": "example.com", "limit": 5}, str(db), True)
    assert result["total"] == 1
    assert result["items"][0]["status_code"] == 200
    assert call_tool("proxy_history", {"method": "POST"}, str(db), True)["total"] == 0

    from pentool.mcp.tools import _mask

    masked = _mask("Host: example.com\nCookie: session=abc123\nAuthorization: Bearer xyz")
    assert "session=abc123" not in masked
    assert "Bearer xyz" not in masked
    assert "Host: example.com" in masked
    assert "Cookie: ***" in masked


def test_scan_status_latest_and_by_id(tmp_path):
    db = tmp_path / "project.db"
    _make_db(db)
    latest = call_tool("scan_status", {}, str(db), True)
    assert latest["total"] == 1
    assert latest["items"][0]["tab_uid"] == "uid-1"
    by_id = call_tool("scan_status", {"scan_id": "uid-1"}, str(db), True)
    assert by_id["total"] == 1
    missing = call_tool("scan_status", {"scan_id": "nope"}, str(db), True)
    assert missing["items"] == []


def test_missing_database_is_defensive_not_a_traceback(tmp_path):
    result = call_tool("findings_list", {}, str(tmp_path / "missing.db"), True)
    assert "error" in result
    assert result["items"] == []
    assert result["total"] == 0


def test_missing_table_is_defensive(tmp_path):
    db = tmp_path / "empty.db"
    sqlite3.connect(str(db)).close()
    result = call_tool("proxy_history", {}, str(db), True)
    assert "error" in result
    assert result["items"] == []
