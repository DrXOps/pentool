"""Security tests conftest."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "security: security-focused tests")


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """Create a throwaway SQLite database file and return its path.

    Guardrail tests exercise real storage/read boundaries against disposable
    data; the shared home directory and the live profile are never touched.
    """
    db_path = tmp_path / "security.db"
    sqlite3.connect(db_path).close()
    return db_path


@pytest.fixture(autouse=True)
def isolated_audit_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect MCP audit records into a per-test temporary file."""
    path = tmp_path / "mcp_audit.jsonl"
    monkeypatch.setenv("PENTOOL_MCP_AUDIT_PATH", str(path))
    return path
