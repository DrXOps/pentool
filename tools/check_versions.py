#!/usr/bin/env python3
"""Check that release-version carriers agree across the Pentool split repos.

Repos (siblings of the pentool checkout unless overridden in tests, or checked out
inside the pentool workspace at ROOT/<name>; the in-workspace checkout wins when both
exist):
- pentool (ROOT): pyproject.toml is the source version; uv.lock package
  `pentool` and optional CHANGELOG.md top heading must agree with it;
  `uv.lock` package `pentool-core` and the `pentool-core` dependency pin must
  agree with pentool-core/pyproject.toml.
- pentool-core (CORE_ROOT): pyproject.toml version, which must equal the
  pentool package version on the shared release train (strict equality for the
  0.7.0 release) and satisfy the `pentool-core` dependency pin in
  pentool/pyproject.toml; must also equal the editable lock entry in uv.lock.
- pentool-mcp (MCP_ROOT, skipped with a note if checkout is absent):
  independent version line (1.0.x) shared by pyproject.toml,
  src/pentool_mcp/server.py SERVER_INFO (+ package __version__ when the dict
  uses __version__) and tests/test_mcp_server.py expected serverInfo; its
  `pentool-core` dependency pin must also allow the core version.

Exit 1 on any mismatch or missing required carrier. Run: python tools/check_versions.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _find_repo(root: Path, name: str) -> Path:
    """Find a split repo checkout: nested in the workspace first, then sibling."""
    for candidate in (root / name, root.parent / name):
        if candidate.is_dir():
            return candidate
    return root.parent / name


CORE_ROOT = _find_repo(ROOT, "pentool-core")
MCP_ROOT = _find_repo(ROOT, "pentool-mcp")

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None

_PRE_STAGE = {"a": 0, "b": 1, "rc": 2}
_VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:(a|b|rc)(\d+))?(?:\.post\d+)?$")
_SPEC_RE = re.compile(r"(>=|<=|==|~=|>|<)\s*([0-9][0-9A-Za-z.\-]*)")


def _toml_data(path: Path) -> dict:
    assert tomllib is not None
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _project_version(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        if tomllib is not None:
            return _toml_data(path).get("project", {}).get("version")
        match = re.search(r'version\s*=\s*"([^"]+)"', path.read_text(encoding="utf-8"))
        return match.group(1) if match else None
    except Exception:
        return None


def _lock_version(lock: Path, package: str) -> str | None:
    if not lock.is_file():
        return None
    try:
        if tomllib is not None:
            for entry in _toml_data(lock).get("package", []):
                if entry.get("name") == package:
                    return entry.get("version")
            return None
        text = lock.read_text(encoding="utf-8")
        match = re.search(rf'name\s*=\s*"{re.escape(package)}"\s*\nversion\s*=\s*"([^"]+)"', text)
        return match.group(1) if match else None
    except Exception:
        return None


def _dependency_spec(pyproject: Path, name: str) -> str | None:
    if not pyproject.is_file():
        return None
    try:
        if tomllib is not None:
            deps = _toml_data(pyproject).get("project", {}).get("dependencies", [])
        else:
            deps = re.findall(r'"([^"]+)"', pyproject.read_text(encoding="utf-8"))
    except Exception:
        return None
    for dep in deps:
        if isinstance(dep, str) and dep.startswith(name):
            rest = dep[len(name) :].strip()
            return rest if rest.startswith(("<", ">", "=", "~")) else ""
    return None


def _parse_version(value: str) -> tuple[tuple[int, int, int], int, int] | None:
    match = _VERSION_RE.match(value.strip())
    if not match:
        return None
    release = tuple(int(part or 0) for part in match.group(1, 2, 3))
    stage = _PRE_STAGE.get(match.group(4), 3)
    return release, stage, int(match.group(5) or 0)


def _spec_allows(version: str, spec: str) -> tuple[bool, str]:
    current = _parse_version(version)
    if current is None:
        return False, f"unparseable version {version!r}"
    parts = [part.strip() for part in spec.split(",") if part.strip()]
    if not parts:
        return False, "empty specifier"
    for part in parts:
        match = _SPEC_RE.fullmatch(part)
        if not match:
            return False, f"unsupported specifier {part!r}"
        op, raw_target = match.groups()
        target = _parse_version(raw_target)
        if target is None:
            return False, f"unparseable specifier {part!r}"
        if op == ">=" and not current >= target:
            return False, f"{version} is below {part}"
        if op == ">" and not current > target:
            return False, f"{version} is not above {part}"
        if op == "<=" and not current <= target:
            return False, f"{version} is above {part}"
        if op == "<" and not current < target:
            return False, f"{version} is not below {part}"
        if op == "==" and not current == target:
            return False, f"{version} does not equal {part}"
        if op == "~=":
            if current < target or current[0][:2] != target[0][:2]:
                return False, f"{version} is outside compatible range {part}"
    return True, ""


def _init_version(mcp_root: Path) -> str | None:
    init = mcp_root / "src" / "pentool_mcp" / "__init__.py"
    if not init.is_file():
        return None
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', init.read_text(encoding="utf-8"), re.M)
    return match.group(1) if match else None


def _version_from_expression(expr: str, mcp_root: Path, literal: str | None) -> str | None:
    expr = expr.strip()
    if literal is not None:
        return literal
    if expr == "__version__":
        return _init_version(mcp_root)
    return None


def _server_carriers(mcp_root: Path) -> tuple[str | None, str | None, str | None]:
    """Return (SERVER_INFO name, SERVER_INFO version, expected test version)."""
    server = mcp_root / "src" / "pentool_mcp" / "server.py"
    if not server.is_file():
        return None, None, None
    text = server.read_text(encoding="utf-8")
    block = re.search(r"SERVER_INFO\s*=\s*\{(.*?)\}", text, re.S)
    if not block:
        return None, None, None
    body = block.group(1)
    name_match = re.search(r'"name"\s*:\s*"([^"]+)"', body)
    version_match = re.search(r'"version"\s*:\s*(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))', body)
    server_name = name_match.group(1) if name_match else None
    server_version = None
    if version_match:
        server_version = _version_from_expression(version_match.group(2) or "", mcp_root, version_match.group(1))

    test = mcp_root / "tests" / "test_mcp_server.py"
    expected = None
    if test.is_file():
        test_text = test.read_text(encoding="utf-8")
        match = re.search(
            r'"serverInfo"\]\s*==\s*\{[^}]*"version"\s*:\s*(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))',
            test_text,
            re.S,
        )
        if match:
            expected = _version_from_expression(match.group(2) or "", mcp_root, match.group(1))
    return server_name, server_version, expected


def main() -> int:
    errors: list[str] = []
    pyproject = ROOT / "pyproject.toml"
    source = _project_version(pyproject)
    if not source:
        print("check_versions: FAIL — cannot read pyproject.toml version", file=sys.stderr)
        return 1

    def check(label: str, value: str | None) -> None:
        if value is None:
            errors.append(f"{label}: carrier not found")
        elif value != source:
            errors.append(f"{label}: {value!r} != pyproject {source!r}")

    carriers = 0
    lock = ROOT / "uv.lock"
    check("uv.lock", _lock_version(lock, "pentool"))
    carriers += 1

    core_pyproject = CORE_ROOT / "pyproject.toml"
    core_version = _project_version(core_pyproject)
    if not CORE_ROOT.is_dir() or core_version is None:
        errors.append(f"pentool-core/pyproject.toml: missing under {CORE_ROOT}")
        core_version = None
    else:
        carriers += 1
        if source != core_version:
            errors.append(f"pentool-core/pyproject.toml: {core_version!r} != pentool pyproject {source!r}")
        locked_core = _lock_version(lock, "pentool-core")
        if locked_core != core_version:
            errors.append(f"uv.lock pentool-core: {locked_core!r} != pentool-core/pyproject.toml {core_version!r}")
        core_pin = _dependency_spec(pyproject, "pentool-core")
        if core_pin is None:
            errors.append("pyproject.toml: pentool-core dependency pin not found")
        else:
            ok, reason = _spec_allows(core_version, core_pin)
            if not ok:
                errors.append(
                    f"pentool-core/pyproject.toml: {core_version!r} does not satisfy "
                    f"pentool pin 'pentool-core{core_pin}' ({reason})"
                )

    mcp_version: str | None = None
    if not MCP_ROOT.is_dir():
        print("check_versions: note — pentool-mcp checkout absent; skipping MCP carriers", file=sys.stderr)
    else:
        mcp_pyproject = MCP_ROOT / "pyproject.toml"
        mcp_version = _project_version(mcp_pyproject)
        if mcp_version is None:
            errors.append(f"pentool-mcp/pyproject.toml: missing under {MCP_ROOT}")
        else:
            carriers += 1
            if core_version is not None:
                mcp_pin = _dependency_spec(mcp_pyproject, "pentool-core")
                if mcp_pin is None:
                    errors.append("pentool-mcp/pyproject.toml: pentool-core dependency pin not found")
                else:
                    ok, reason = _spec_allows(core_version, mcp_pin)
                    if not ok:
                        errors.append(
                            f"pentool-core/pyproject.toml: {core_version!r} does not satisfy "
                            f"pentool-mcp pin 'pentool-core{mcp_pin}' ({reason})"
                        )
            server_name, server_version, expected = _server_carriers(MCP_ROOT)
            if server_version is None:
                errors.append("pentool-mcp/src/pentool_mcp/server.py: SERVER_INFO version not found")
            elif server_version != mcp_version:
                errors.append(f"pentool-mcp/src/pentool_mcp/server.py: {server_version!r} != pyproject {mcp_version!r}")
            else:
                carriers += 1
            if server_name is not None and server_name != "pentool-mcp":
                errors.append(
                    f"pentool-mcp/src/pentool_mcp/server.py: SERVER_INFO name {server_name!r} != 'pentool-mcp'"
                )
            if expected is None:
                errors.append("pentool-mcp/tests/test_mcp_server.py: expected serverInfo version not found")
            elif expected != mcp_version:
                errors.append(f"pentool-mcp/tests/test_mcp_server.py: {expected!r} != pyproject {mcp_version!r}")
            else:
                carriers += 1

    changelog = ROOT / "CHANGELOG.md"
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
    print(
        f"check_versions: OK — pentool {source}, pentool-core {core_version}, "
        f"pentool-mcp {mcp_version or 'absent'} across {carriers} carriers"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
