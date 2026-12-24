"""Security guardrail tests (QUALITY-PLAN Q8).

Three behaviour tests over real production boundaries, using only disposable
data (``tmp_path`` + a throwaway SQLite file):

1. export path safety - the MCP intruder export path comes from the configured
   export directory and the clock, never from finding/target data;
2. no secret leakage - a token stored in the project DB or passed in tool
   arguments never reaches MCP output, the audit log or the application log;
3. licence gate fails closed - absent, forged and expired licences deny a
   PRO-gated feature instead of allowing it.
"""

from __future__ import annotations

import base64
import csv
import json
import logging
import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pentool.core import license as license_module

# MCP-SPLIT M5: the MCP server moved out of pentool into the pentool-mcp package.
# pentool-only CI does not put pentool-mcp on the path -> honest skip there; locally
# (PYTHONPATH including pentool-mcp/src) the guardrail assertions run against it.
tools = pytest.importorskip("pentool_mcp.tools")
intruder_tools = pytest.importorskip("pentool_mcp.handlers.intruder_tools")

# Obviously fake token value; never a real credential.
FAKE_TOKEN = "sk-fake-qa-token-0123456789abcdef"  # pragma: allowlist secret


class _FakeExportApi:
    """Stub Intruder API that writes the supplied rows to whatever path it gets."""

    def __init__(self, rows: list[tuple[str, str]]) -> None:
        self._rows = rows
        self.written_path: str | None = None

    def export_csv(self, path: str) -> None:
        self.written_path = path
        with open(path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["target", "payload"])
            writer.writerows(self._rows)


class _FakeExportRuntime:
    """Runtime double exposing only what the ``intruder_export`` handler reads."""

    def __init__(self, export_dir: str | None, rows: list[tuple[str, str]]) -> None:
        self.export_dir = export_dir
        self.api_obj = _FakeExportApi(rows)

    def api(self, name: str) -> _FakeExportApi:
        assert name == "intruder"
        return self.api_obj


class _LogCollector(logging.Handler):
    """Collects messages written through the application logger."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def test_export_path_is_not_derived_from_finding_data(tmp_path: Path) -> None:
    """Hostile finding/target values cannot steer the export file path.

    Traversal, absolute-path and Windows-separator payloads go into the CSV
    content; the file is created strictly under the configured export
    directory with a clock-based name. Without an export_dir the handler
    refuses and writes nothing at all.
    """
    hostile_rows = [
        ("http://example.com/../../escape.csv", "../../escape.csv"),
        ("C:\\escape.csv", "../../../../Windows/win.ini"),
        ("../evil-target", "..\\..\\escape.csv"),
    ]
    exports = tmp_path / "exports"
    runtime = _FakeExportRuntime(str(exports), hostile_rows)

    result = intruder_tools.HANDLERS["intruder_export"]({}, runtime)

    assert "error" not in result
    out_path = Path(result["path"]).resolve()
    assert result["exists"] is True
    assert out_path.parent == exports.resolve()
    assert re.fullmatch(r"intruder-\d+\.csv", out_path.name)
    created = sorted(p.resolve() for p in tmp_path.rglob("*") if p.is_file())
    assert created == [out_path]
    content = out_path.read_text(encoding="utf-8")
    assert "../../escape.csv" in content
    assert "C:\\escape.csv" in content
    assert not (tmp_path / "escape.csv").exists()
    assert not (tmp_path.parent / "escape.csv").exists()

    before = sorted(p.resolve() for p in tmp_path.rglob("*"))
    runtime.export_dir = None
    refused = intruder_tools.HANDLERS["intruder_export"]({}, runtime)
    assert refused == {"error": "export_dir_not_configured"}
    assert sorted(p.resolve() for p in tmp_path.rglob("*")) == before


def test_no_secret_leakage_in_mcp_output_and_audit_log(
    temp_db: Path,
    isolated_audit_log: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured token never appears in MCP tool output or log records.

    Normal path: the token lives in a stored request URL in the project DB and
    is returned by ``proxy_history``; the response and the audit record mask it.
    Error path: tool arguments carrying the token into a failing call are masked
    in the audit record as well, and the application log stays clean.
    """
    token = FAKE_TOKEN
    with sqlite3.connect(temp_db) as conn:
        conn.execute(
            "CREATE TABLE requests (id INTEGER PRIMARY KEY, timestamp REAL, host TEXT, method TEXT, "
            "url TEXT, status_code INTEGER, length INTEGER, mime_type TEXT)"
        )
        conn.execute(
            "INSERT INTO requests (id, timestamp, host, method, url, status_code, length, mime_type) "
            "VALUES (1, 1700000000.0, 'example.com', 'GET', ?, 200, 100, 'text/html')",
            (f"http://example.com/api?token={token}&page=1",),
        )
    runtime = SimpleNamespace(db_path=str(temp_db), read_only=True, unsafe_any_host=False, allowed=lambda name: True)

    handler_name = "fake_security_probe"
    handlers = dict(tools._HANDLERS)
    handlers[handler_name] = lambda args, rt: {"error": "upstream_failed"}
    monkeypatch.setattr(tools, "_HANDLERS", handlers)

    collector = _LogCollector()
    app_logger = logging.getLogger("pentool")
    old_level = app_logger.level
    app_logger.setLevel(logging.DEBUG)
    app_logger.addHandler(collector)
    try:
        result = tools.call_tool("proxy_history", {"host": "example.com"}, rt=runtime)
        err_args = {
            "api_key": token,
            "raw_request": f"GET /x HTTP/1.1\r\nAuthorization: Bearer {token}\r\nHost: example.com",
            "url": f"http://example.com/login?token={token}",
        }
        err_result = tools.call_tool(handler_name, err_args, rt=runtime)
    finally:
        app_logger.removeHandler(collector)
        app_logger.setLevel(old_level)

    assert result["total"] == 1
    assert result["items"][0]["url"] == "http://example.com/api?token=***&page=1"
    assert token not in json.dumps(result)
    assert err_result["error"] == "upstream_failed"
    assert token not in json.dumps(err_result)

    lines = isolated_audit_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    ok_record, err_record = (json.loads(line) for line in lines)
    assert ok_record["tool"] == "proxy_history"
    assert ok_record["ok"] is True
    assert err_record["tool"] == handler_name
    assert err_record["ok"] is False
    assert err_record["error"] == "upstream_failed"
    assert err_record["args"]["api_key"] == "***"
    audit_text = isolated_audit_log.read_text(encoding="utf-8")
    assert token not in audit_text
    assert token not in "\n".join(collector.messages)


def _sign_verdict(
    private_key: Ed25519PrivateKey,
    *,
    valid: bool,
    plan: str,
    features: list[str],
    expires: str | None,
    machine_id: str,
    ts: int,
) -> str:
    """Sign a licence verdict with a throwaway ed25519 key (test fixtures only)."""
    payload = license_module._canonical_license_payload(valid, plan, features, expires, machine_id, ts)
    return base64.b64encode(private_key.sign(payload)).decode("ascii")


def test_license_gate_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Absent, forged and expired licences deny a PRO-gated feature.

    Covers the on-disk cache verification (missing file, unsigned entry, signed
    but expired entry), a label that claims the feature while invalid, and the
    runtime gate on a PRO-gated MCP tool, including a licence read that raises.
    """
    monkeypatch.setattr(license_module, "_LICENSE_FILE", tmp_path / "missing.dat")
    absent = license_module.get_license()
    assert absent.valid is False
    assert absent.has_feature("scanner_pro") is False
    assert absent.is_pro() is False

    claims = license_module.LicenseInfo(valid=False, plan="pro", features=["scanner_pro", "reports_pro"])
    assert claims.has_feature("scanner_pro") is False

    machine = license_module.get_machine_id()
    ts = int(time.time() * 1000)
    forged = {
        "valid": True,
        "plan": "pro",
        "features": ["scanner_pro"],
        "expires": None,
        "machine_id": machine,
        "license_key": "PTOOL-FAKE-0000-0000",
        "ts": ts,
    }
    forged_file = tmp_path / "forged.dat"
    forged_file.write_text(json.dumps(forged), encoding="utf-8")
    monkeypatch.setattr(license_module, "_LICENSE_FILE", forged_file)
    unsigned = license_module.get_license()
    assert unsigned.valid is False
    assert unsigned.has_feature("scanner_pro") is False
    assert "unsigned" in unsigned.error.lower()

    private_key = Ed25519PrivateKey.generate()
    public_b64 = base64.b64encode(
        private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    monkeypatch.setattr(license_module, "_LICENSE_SIGNING_PUBLIC_KEY_B64", public_b64)
    expires = "2020-01-01T00:00:00Z"
    expired_entry = {
        **forged,
        "expires": expires,
        "sig": _sign_verdict(
            private_key,
            valid=True,
            plan="pro",
            features=["scanner_pro"],
            expires=expires,
            machine_id=machine,
            ts=ts,
        ),
    }
    expired_file = tmp_path / "expired.dat"
    expired_file.write_text(json.dumps(expired_entry), encoding="utf-8")
    monkeypatch.setattr(license_module, "_LICENSE_FILE", expired_file)
    expired = license_module.get_license()
    assert expired.valid is False
    assert expired.has_feature("scanner_pro") is False
    assert "expired" in expired.error.lower()

    runtime = SimpleNamespace(read_only=True, unsafe_any_host=False, allowed=lambda name: True)
    tool_name = "fake_pro_gated_probe"
    handlers = dict(tools._HANDLERS)
    handlers[tool_name] = lambda args, rt: {"ok": True}
    monkeypatch.setattr(tools, "_HANDLERS", handlers)
    monkeypatch.setattr(tools, "_PRO_FEATURES", {**tools._PRO_FEATURES, tool_name: "scanner_pro"})

    license_module.refresh_session_license(license_module.LicenseInfo(valid=False, plan="free", features=[]))
    denied = tools.call_tool(tool_name, {}, rt=runtime)
    assert denied == {"error": f"license_required: {tool_name} needs PRO (scanner_pro)"}

    license_module.refresh_session_license(license_module.LicenseInfo(valid=True, plan="pro", features=["scanner_pro"]))
    allowed = tools.call_tool(tool_name, {}, rt=runtime)
    assert allowed == {"ok": True}

    def _boom() -> license_module.LicenseInfo:
        raise RuntimeError("licence store unavailable")

    monkeypatch.setattr(license_module, "get_session_license", _boom)
    failed = tools.call_tool(tool_name, {}, rt=runtime)
    assert failed == {"error": f"license_required: {tool_name} needs PRO (scanner_pro)"}
