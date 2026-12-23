"""Live stdio smoke tests for the Agent MCP server.

Spawns `python -m pentool mcp serve` as a real subprocess and pipes JSON-RPC
lines over stdin/stdout. No network: every active call is refused before any
I/O (PRO gate / scope guard). If the process cannot be spawned (e.g. the CLI's
log directory is not writable in a sandbox), the tests skip with a reason
instead of failing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_TMP = Path(__file__).resolve().parent / "_live_tmp"

_DESIGN_TOOLS = {
    "project_info",
    "proxy_status",
    "proxy_start",
    "proxy_stop",
    "proxy_history",
    "proxy_request_get",
    "proxy_intercept_list",
    "proxy_intercept_forward",
    "proxy_intercept_drop",
    "proxy_intercept_set",
    "proxy_match_replace",
    "repeater_send",
    "repeater_history",
    "repeater_tabs",
    "intruder_start",
    "intruder_status",
    "intruder_control",
    "intruder_results",
    "intruder_payloads",
    "intruder_export",
    "scan_start",
    "scan_status",
    "scan_stop",
    "findings_list",
    "scan_stats",
    "scan_report",
    "spider_crawl",
    "spider_status",
    "spider_stop",
    "target_tree",
    "target_node",
    "target_scope",
    "decoder_operations",
    "decoder_op",
    "decoder_chain",
    "decoder_smart",
    "comparer_diff",
    "sequencer_analyze",
    "oast_token",
    "oast_interactions",
    "license_status",
    "ai_status",
    "config_get",
    "docs_list",
    "docs_search",
    "docs_read",
    "plugins_list",
}


@pytest.fixture
def live_env():
    """Temp dir + config file so the CLI never touches the real home dir."""
    _TMP.mkdir(parents=True, exist_ok=True)
    cfg = _TMP / "config.yaml"
    cfg.write_text("log_level: INFO\nscope: []\n", encoding="utf-8")
    audit = _TMP / "audit.jsonl"
    if audit.exists():
        audit.unlink()
    yield {"cfg": cfg, "audit": audit}
    shutil.rmtree(_TMP, ignore_errors=True)


def _spawn(args: list[str], lines: list[str], env_extra: dict[str, str]) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(_REPO), str(_REPO / "develop" / "devops")])
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pentool", "--config", env_extra["_cfg"], "mcp", "serve", *args],
        input="".join(line + "\n" for line in lines),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(_REPO),
        env=env,
        timeout=120,
    )


def _run_live(args: list[str], lines: list[str], live_env) -> list[dict]:
    proc = _spawn(
        args,
        lines,
        {"_cfg": str(live_env["cfg"]), "PENTOOL_MCP_AUDIT_PATH": str(live_env["audit"])},
    )
    if proc.returncode != 0 and not proc.stdout.strip():
        pytest.skip(f"live MCP server could not start: rc={proc.returncode} err={proc.stderr[:200]}")
    raw = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    for line in raw:
        json.loads(line)  # every stdout line must be JSON (no logs leaked)
    return [json.loads(ln) for ln in raw]


def test_live_protocol_tools_list_and_readonly(live_env):
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "server/discover"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        json.dumps(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "docs_list", "arguments": {}}}
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "decoder_operations", "arguments": {}},
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "scan_start", "arguments": {"target": "https://example.com"}},
            }
        ),
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "nope/nope"}),
        "this is not json",
    ]
    responses = {m.get("id"): m for m in _run_live([], lines, live_env) if "id" in m}

    assert responses[1]["result"]["resultType"] == "complete"
    assert responses[2]["result"]["serverInfo"]["name"] == "pentool"
    names = [t["name"] for t in responses[3]["result"]["tools"]]
    assert len(names) == len(set(names))
    assert len(names) == 47
    assert _DESIGN_TOOLS - set(names) == set()
    assert responses[4]["result"]["isError"] is False
    assert responses[4]["result"]["structuredContent"]["total"] == 8
    assert responses[5]["result"]["isError"] is False
    assert responses[5]["result"]["structuredContent"]["total"] > 0
    assert responses[6]["result"]["isError"] is True
    assert "tool_blocked_in_read_only_mode" in responses[6]["result"]["content"][0]["text"]
    assert responses[7]["error"]["code"] == -32601
    assert responses[None]["error"]["code"] == -32700


def test_live_active_mode_license_and_scope_denies(live_env):
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "scan_start", "arguments": {"target": "https://example.com"}},
            }
        ),
        json.dumps(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "proxy_status", "arguments": {}}}
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "repeater_send",
                    "arguments": {
                        "raw_request": "GET / HTTP/1.1\r\nHost: example.invalid\r\nAuthorization: Bearer FAKE-SECRET-VALUE\r\nCookie: session=abc123\r\n\r\n"
                    },
                },
            }
        ),
    ]
    responses = {m.get("id"): m for m in _run_live(["--allow-active"], lines, live_env) if "id" in m}

    scan = responses[2]["result"]
    assert scan["isError"] is True
    # No licence in the test environment: the PRO gate fires before the scope guard.
    assert "license_required: scan_start needs PRO (scanner_pro)" in scan["content"][0]["text"]

    status = responses[3]["result"]
    assert status["isError"] is False
    assert isinstance(status["structuredContent"], dict)

    send = responses[4]["result"]
    assert send["isError"] is True
    # repeater_send is PRO-gated: with no licence the PRO gate fires before the scope guard.
    assert "license_required: repeater_send needs PRO (scanner_pro)" in send["content"][0]["text"]

    audit_text = live_env["audit"].read_text(encoding="utf-8")
    records = [json.loads(ln) for ln in audit_text.splitlines() if ln.strip()]
    tools_logged = [r["tool"] for r in records]
    assert tools_logged == ["scan_start", "proxy_status", "repeater_send"]
    by_tool = {r["tool"]: r for r in records}
    scan_rec = by_tool["scan_start"]
    assert scan_rec["ok"] is False and scan_rec["error"] == "license_required"
    status_rec = by_tool["proxy_status"]
    assert status_rec["ok"] is True
    send_rec = by_tool["repeater_send"]
    assert send_rec["ok"] is False and send_rec["error"] == "license_required"
    assert send_rec["read_only"] is False and send_rec["unsafe_any_host"] is False
    # Masking: the audit line keeps the arguments but never the header values.
    raw_arg = send_rec["args"]["raw_request"]
    assert "FAKE-SECRET-VALUE" not in audit_text
    assert "session=abc123" not in audit_text
    assert "Authorization: ***" in raw_arg and "Cookie: ***" in raw_arg
