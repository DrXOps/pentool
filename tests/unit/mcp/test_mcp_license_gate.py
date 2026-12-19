"""PRO MCP tools require scanner_pro; proxy_history stays free."""

from __future__ import annotations

import sqlite3

import pytest

from pentool.core.license import LicenseInfo
from pentool.mcp.tools import call_tool


def test_findings_list_requires_pro(tmp_path):
    free = LicenseInfo(valid=False, plan="free", features=[])
    import pentool.core.license as lic

    orig = lic.get_session_license
    lic.get_session_license = lambda: free
    try:
        db = tmp_path / "p.db"
        sqlite3.connect(db).close()
        result = call_tool("findings_list", {}, str(db), True)
        assert "license_required" in str(result.get("error", ""))
    finally:
        lic.get_session_license = orig


def test_proxy_history_is_free(tmp_path):
    free = LicenseInfo(valid=False, plan="free", features=[])
    import pentool.core.license as lic

    orig = lic.get_session_license
    lic.get_session_license = lambda: free
    try:
        db = tmp_path / "p.db"
        sqlite3.connect(db).close()
        result = call_tool("proxy_history", {}, str(db), True)
        assert "license_required" not in str(result.get("error", ""))
    finally:
        lic.get_session_license = orig
