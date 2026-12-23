"""Tests: tools/check_versions.py — CHANGELOG.md is an optional carrier.

The real tree is never touched: each test builds a minimal fake repo in tmp_path
and points the loaded tool's ROOT at it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parents[3] / "tools" / "check_versions.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_versions", _TOOL)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def version_tree(tmp_path: Path):
    module = _load()
    version = "0.6.3"
    (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
    (tmp_path / "uv.lock").write_text(f'[[package]]\nname = "pentool"\nversion = "{version}"\n', encoding="utf-8")
    mcp_dir = tmp_path / "pentool" / "mcp"
    mcp_dir.mkdir(parents=True)
    (mcp_dir / "server.py").write_text(
        f'SERVER_INFO = {{"name": "pentool", "version": "{version}"}}\n', encoding="utf-8"
    )
    test_dir = tmp_path / "tests" / "unit" / "mcp"
    test_dir.mkdir(parents=True)
    (test_dir / "test_mcp_server.py").write_text(
        f'def test_info():\n    assert x["serverInfo"] == {{"name": "pentool", "version": "{version}"}}\n',
        encoding="utf-8",
    )
    module.ROOT = tmp_path
    return module, tmp_path


def test_missing_changelog_is_optional(version_tree, capsys):
    module, _root = version_tree
    assert module.main() == 0
    captured = capsys.readouterr()
    assert "check_versions: OK" in captured.out
    assert "across 4 carriers" in captured.out
    assert "CHANGELOG.md absent" in captured.err


def test_present_matching_changelog_is_checked(version_tree, capsys):
    module, root = version_tree
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [0.6.3] - 2026-01-01\n", encoding="utf-8")
    assert module.main() == 0
    captured = capsys.readouterr()
    assert "check_versions: OK" in captured.out
    assert "across 5 carriers" in captured.out
    assert "CHANGELOG.md absent" not in captured.err


def test_present_mismatched_changelog_fails(version_tree, capsys):
    module, root = version_tree
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [0.5.0] - 2026-01-01\n", encoding="utf-8")
    assert module.main() == 1
    captured = capsys.readouterr()
    assert "check_versions: FAIL" in captured.err
    assert "CHANGELOG.md" in captured.err


def test_required_carrier_mismatch_still_fails(version_tree, capsys):
    module, root = version_tree
    (root / "uv.lock").write_text('[[package]]\nname = "pentool"\nversion = "0.0.1"\n', encoding="utf-8")
    assert module.main() == 1
    captured = capsys.readouterr()
    assert "check_versions: FAIL" in captured.err
    assert "uv.lock" in captured.err
    assert "CHANGELOG.md: missing" not in captured.err
