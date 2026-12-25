"""Tests: tools/check_versions.py — split-repo version carriers.

The real tree is never touched: each test builds a minimal fake workspace in
tmp_path (pentool root + sibling or nested pentool-core and pentool-mcp) and
points the loaded tool's ROOT/CORE_ROOT/MCP_ROOT at it.
"""

from __future__ import annotations

import importlib.util
import shutil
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
    version = "0.7.0"
    core_version = "0.7.0"
    mcp_version = "1.0.0"
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nversion = "{version}"\ndependencies = ["pentool-core>=0.7,<0.8"]\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text(
        f'[[package]]\nname = "pentool"\nversion = "{version}"\n\n'
        f'[[package]]\nname = "pentool-core"\nversion = "{core_version}"\n',
        encoding="utf-8",
    )

    core = tmp_path / "pentool-core"
    core.mkdir()
    (core / "pyproject.toml").write_text(
        f'[project]\nname = "pentool-core"\nversion = "{core_version}"\n', encoding="utf-8"
    )

    mcp = tmp_path / "pentool-mcp"
    pkg = mcp / "src" / "pentool_mcp"
    pkg.mkdir(parents=True)
    tests_dir = mcp / "tests"
    tests_dir.mkdir()
    (mcp / "pyproject.toml").write_text(
        f'[project]\nname = "pentool-mcp"\nversion = "{mcp_version}"\ndependencies = ["pentool-core>=0.7,<0.8"]\n',
        encoding="utf-8",
    )
    (pkg / "__init__.py").write_text(f'__version__ = "{mcp_version}"\n', encoding="utf-8")
    (pkg / "server.py").write_text(
        'from pentool_mcp import __version__\nSERVER_INFO = {"name": "pentool-mcp", "version": __version__}\n',
        encoding="utf-8",
    )
    (tests_dir / "test_mcp_server.py").write_text(
        'def test_info():\n    assert x["serverInfo"] == {"name": "pentool-mcp", "version": __version__}\n',
        encoding="utf-8",
    )
    module.ROOT = tmp_path
    module.CORE_ROOT = core
    module.MCP_ROOT = mcp
    return module, tmp_path


def test_missing_changelog_is_optional(version_tree, capsys):
    module, _root = version_tree
    assert module.main() == 0
    captured = capsys.readouterr()
    assert "check_versions: OK" in captured.out
    assert "across 5 carriers" in captured.out
    assert "CHANGELOG.md absent" in captured.err


def test_present_matching_changelog_is_checked(version_tree, capsys):
    module, root = version_tree
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [0.7.0] - 2026-01-01\n", encoding="utf-8")
    assert module.main() == 0
    captured = capsys.readouterr()
    assert "check_versions: OK" in captured.out
    assert "across 6 carriers" in captured.out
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


def test_core_version_must_satisfy_pins(version_tree, capsys):
    module, root = version_tree
    core = root / "pentool-core" / "pyproject.toml"
    core.write_text('[project]\nname = "pentool-core"\nversion = "0.8.0"\n', encoding="utf-8")
    (root / "uv.lock").write_text(
        '[[package]]\nname = "pentool"\nversion = "0.7.0"\n\n[[package]]\nname = "pentool-core"\nversion = "0.8.0"\n',
        encoding="utf-8",
    )
    assert module.main() == 1
    captured = capsys.readouterr()
    assert "check_versions: FAIL" in captured.err
    assert "does not satisfy" in captured.err
    assert "pentool-core" in captured.err


def test_pentool_and_core_versions_must_match(version_tree, capsys):
    module, root = version_tree
    core = root / "pentool-core" / "pyproject.toml"
    core.write_text('[project]\nname = "pentool-core"\nversion = "0.7.1"\n', encoding="utf-8")
    (root / "uv.lock").write_text(
        '[[package]]\nname = "pentool"\nversion = "0.7.0"\n\n[[package]]\nname = "pentool-core"\nversion = "0.7.1"\n',
        encoding="utf-8",
    )
    assert module.main() == 1
    captured = capsys.readouterr()
    assert "!= pentool pyproject" in captured.err
    assert "0.7.1" in captured.err


def test_core_lock_must_match_core_pyproject(version_tree, capsys):
    module, root = version_tree
    (root / "uv.lock").write_text(
        '[[package]]\nname = "pentool"\nversion = "0.7.0"\n\n[[package]]\nname = "pentool-core"\nversion = "0.7.0a2"\n',
        encoding="utf-8",
    )
    assert module.main() == 1
    captured = capsys.readouterr()
    assert "uv.lock pentool-core" in captured.err


def test_mcp_version_can_be_independent_but_carriers_must_agree(version_tree, capsys):
    module, root = version_tree
    pkg = root / "pentool-mcp" / "src" / "pentool_mcp"
    (pkg / "__init__.py").write_text('__version__ = "2.3.4"\n', encoding="utf-8")
    mcp_pyproject = root / "pentool-mcp" / "pyproject.toml"
    mcp_pyproject.write_text(
        '[project]\nname = "pentool-mcp"\nversion = "2.3.4"\ndependencies = ["pentool-core>=0.7,<0.8"]\n',
        encoding="utf-8",
    )
    assert module.main() == 0
    captured = capsys.readouterr()
    assert "check_versions: OK" in captured.out
    assert "pentool-mcp 2.3.4" in captured.out

    (pkg / "server.py").write_text(
        'SERVER_INFO = {"name": "pentool-mcp", "version": "9.9.9"}\n',
        encoding="utf-8",
    )
    assert module.main() == 1
    captured = capsys.readouterr()
    assert "server.py" in captured.err
    assert "9.9.9" in captured.err


def test_mcp_test_carrier_mismatch_fails(version_tree, capsys):
    module, root = version_tree
    test = root / "pentool-mcp" / "tests" / "test_mcp_server.py"
    test.write_text(
        'def test_info():\n    assert x["serverInfo"] == {"name": "pentool-mcp", "version": "0.0.1"}\n',
        encoding="utf-8",
    )
    assert module.main() == 1
    captured = capsys.readouterr()
    assert "tests/test_mcp_server.py" in captured.err
    assert "0.0.1" in captured.err


def test_mcp_checkout_is_optional_with_note(version_tree, capsys):
    module, root = version_tree
    module.MCP_ROOT = root / "no-such-pentool-mcp"
    assert module.main() == 0
    captured = capsys.readouterr()
    assert "check_versions: OK" in captured.out
    assert "across 2 carriers" in captured.out
    assert "pentool-mcp checkout absent" in captured.err


def test_find_repo_prefers_nested_then_sibling(tmp_path: Path) -> None:
    module = _load()
    pentool_root = tmp_path / "work" / "pentool"
    pentool_root.mkdir(parents=True)
    sibling_core = tmp_path / "work" / "pentool-core"
    sibling_core.mkdir()
    assert module._find_repo(pentool_root, "pentool-core") == sibling_core

    nested_core = pentool_root / "pentool-core"
    nested_core.mkdir()
    assert module._find_repo(pentool_root, "pentool-core") == nested_core
    assert module._find_repo(pentool_root, "pentool-mcp") == tmp_path / "work" / "pentool-mcp"


def test_nested_workspace_layout_is_accepted(version_tree, capsys) -> None:
    module, root = version_tree
    workspace = root / "ci-workspace"
    pentool_root = workspace / "pentool"
    pentool_root.mkdir(parents=True)
    for filename in ("pyproject.toml", "uv.lock"):
        shutil.copy(root / filename, pentool_root / filename)
    shutil.copytree(root / "pentool-core", pentool_root / "pentool-core")
    shutil.copytree(root / "pentool-mcp", pentool_root / "pentool-mcp")

    module.ROOT = pentool_root
    module.CORE_ROOT = module._find_repo(pentool_root, "pentool-core")
    module.MCP_ROOT = module._find_repo(pentool_root, "pentool-mcp")

    assert module.main() == 0
    captured = capsys.readouterr()
    assert "check_versions: OK" in captured.out
    assert "across 5 carriers" in captured.out
    assert "pentool-core checkout absent" not in captured.err
