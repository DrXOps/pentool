#!/usr/bin/env python3
"""Check that every release-version carrier agrees with pyproject.toml.

Carriers checked (all relative to the repo root):
- pyproject.toml [project].version (the single source);
- uv.lock package `pentool`;
- pentool/mcp/server.py SERVER_INFO version;
- tests/unit/mcp/test_mcp_server.py expected serverInfo version;
- CHANGELOG.md top version heading (optional: skipped with a note when absent).

Exit 1 on any mismatch or missing required carrier. Run: python tools/check_versions.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None


def _toml_version(path: Path) -> str | None:
    if tomllib is not None:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        if path.name == "uv.lock":
            for package in data.get("package", []):
                if package.get("name") == "pentool":
                    return package.get("version")
            return None
        return data.get("project", {}).get("version")
    text = path.read_text(encoding="utf-8")
    match = re.search(r'name\s*=\s*"pentool"\s*\nversion\s*=\s*"([^"]+)"', text)
    if match:
        return match.group(1)
    match = re.search(r'version\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else None


def main() -> int:
    errors: list[str] = []
    pyproject = ROOT / "pyproject.toml"
    source = _toml_version(pyproject)
    if not source:
        print("check_versions: FAIL — cannot read pyproject.toml version", file=sys.stderr)
        return 1

    def check(label: str, value: str | None) -> None:
        if value is None:
            errors.append(f"{label}: carrier not found")
        elif value != source:
            errors.append(f"{label}: {value!r} != pyproject {source!r}")

    check("uv.lock", _toml_version(ROOT / "uv.lock"))

    server = ROOT / "pentool" / "mcp" / "server.py"
    if server.is_file():
        text = server.read_text(encoding="utf-8")
        match = re.search(r'SERVER_INFO\s*=\s*\{[^}]*"version"\s*:\s*"([^"]+)"', text)
        check("pentool/mcp/server.py", match.group(1) if match else None)
    else:
        errors.append("pentool/mcp/server.py: missing")

    test = ROOT / "tests" / "unit" / "mcp" / "test_mcp_server.py"
    if test.is_file():
        text = test.read_text(encoding="utf-8")
        match = re.search(r'"serverInfo"\]\s*==\s*\{[^}]*"version"\s*:\s*"([^"]+)"', text)
        check("tests/unit/mcp/test_mcp_server.py", match.group(1) if match else None)
    else:
        errors.append("tests/unit/mcp/test_mcp_server.py: missing")

    changelog = ROOT / "CHANGELOG.md"
    carriers = 4
    if changelog.is_file():
        text = changelog.read_text(encoding="utf-8")
        match = re.search(r"^##\s+\[?v?([0-9][0-9A-Za-z.\-]*)\]?", text, re.M)
        check("CHANGELOG.md", match.group(1) if match else None)
        carriers += 1
    else:
        print("check_versions: note — CHANGELOG.md absent; skipping optional carrier", file=sys.stderr)

    if errors:
        print("check_versions: FAIL", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"check_versions: OK — {source} across {carriers} carriers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
