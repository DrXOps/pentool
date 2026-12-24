"""M14 compatibility matrix: pentool ↔ pentool-core ↔ pentool-mcp (and optional pro).

The 0.7.0 release train keeps pentool and pentool-core on the same version; pentool-mcp
uses its own independent 1.0.x line. Each consumer's `pentool-core` pin must allow the
core version, and both packages pin `pentool-core>=0.7,<0.8`.
"""

from __future__ import annotations

import re
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.10: tomli is a pytest dependency there
    import tomli as tomllib  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[2]


def _find_repo(root: Path, name: str) -> Path:
    """Find a split repo checkout: nested in the workspace first, then sibling."""
    for candidate in (root / name, root.parent / name):
        if (candidate / "pyproject.toml").is_file():
            return candidate
    return root.parent / name


CORE_ROOT = _find_repo(ROOT, "pentool-core")
MCP_ROOT = _find_repo(ROOT, "pentool-mcp")

_VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:(a|b|rc)(\d+))?(?:\.post\d+)?$")
_SPEC_RE = re.compile(r"(>=|<=|==|~=|>|<)\s*([0-9][0-9A-Za-z.\-]*)")
_PRE_STAGE = {"a": 0, "b": 1, "rc": 2}


def _load(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _parse_version(value: str) -> tuple[tuple[int, int, int], int, int] | None:
    match = _VERSION_RE.match(value.strip())
    if not match:
        return None
    release = tuple(int(part or 0) for part in match.group(1, 2, 3))
    return release, _PRE_STAGE.get(match.group(4), 3), int(match.group(5) or 0)


def _spec_allows(version: str, spec: str) -> bool:
    current = _parse_version(version)
    assert current is not None, f"unparseable version {version!r}"
    parts = [part.strip() for part in spec.split(",") if part.strip()]
    assert parts, "empty dependency specifier"
    for part in parts:
        match = _SPEC_RE.fullmatch(part)
        assert match, f"unsupported specifier {part!r}"
        op, raw_target = match.groups()
        target = _parse_version(raw_target)
        assert target is not None, f"unparseable specifier {part!r}"
        if op == ">=":
            assert current >= target, f"{version} is below {part}"
        elif op == ">":
            assert current > target, f"{version} is not above {part}"
        elif op == "<=":
            assert current <= target, f"{version} is above {part}"
        elif op == "<":
            assert current < target, f"{version} is not below {part}"
        elif op == "==":
            assert current == target, f"{version} does not equal {part}"
        elif op == "~=":
            assert current >= target and current[0][:2] == target[0][:2], f"{version} outside {part}"
    return True


def _core_pin(pyproject: Path) -> str:
    data = _load(pyproject)
    for dep in data.get("project", {}).get("dependencies", []):
        if isinstance(dep, str) and dep.startswith("pentool-core"):
            spec = dep[len("pentool-core") :].strip()
            assert spec, f"{pyproject}: pentool-core dependency has no version pin"
            return spec
    raise AssertionError(f"{pyproject}: pentool-core dependency pin not found")


def test_pentool_core_sibling_and_pin_coherence() -> None:
    core_pyproject = CORE_ROOT / "pyproject.toml"
    assert core_pyproject.is_file(), f"pentool-core checkout missing at {CORE_ROOT}"
    core_data = _load(core_pyproject)
    assert core_data["project"]["name"] == "pentool-core"
    core_version = core_data["project"]["version"]
    assert core_version == "0.7.0"
    parsed = _parse_version(core_version)
    assert parsed is not None
    assert parsed[0][:2] == (0, 7), f"pentool-core must stay on the 0.7 train, got {core_version}"

    pentool_data = _load(ROOT / "pyproject.toml")
    assert pentool_data["project"]["name"] == "pentool"
    pentool_version = pentool_data["project"]["version"]
    assert pentool_version == "0.7.0"
    assert pentool_version == core_version, "pentool and pentool-core share the 0.7.0 train"
    pin = _core_pin(ROOT / "pyproject.toml")
    assert pin == ">=0.7,<0.8"
    _spec_allows(core_version, pin)

    lock = ROOT / "uv.lock"
    if lock.is_file():
        packages = {p.get("name"): p.get("version") for p in _load(lock).get("package", [])}
        assert packages.get("pentool-core") == core_version
        assert packages.get("pentool") == pentool_data["project"]["version"]


def test_pentool_mcp_independent_version_pins_core() -> None:
    mcp_pyproject = MCP_ROOT / "pyproject.toml"
    if not mcp_pyproject.is_file():
        return  # sibling checkout absent (e.g. minimal pentool-only CI)
    core_version = _load(CORE_ROOT / "pyproject.toml")["project"]["version"]
    mcp_data = _load(mcp_pyproject)
    assert mcp_data["project"]["name"] == "pentool-mcp"
    mcp_version = mcp_data["project"]["version"]
    assert mcp_version == "1.0.1"
    parsed = _parse_version(mcp_version)
    assert parsed is not None
    assert parsed[0][0] == 1, f"pentool-mcp uses its own 1.x version, got {mcp_version}"
    mcp_pin = _core_pin(mcp_pyproject)
    assert mcp_pin == ">=0.7,<0.8"
    _spec_allows(core_version, mcp_pin)


def test_optional_pentool_pro_pin_if_metadata_present() -> None:
    pro_pyproject = ROOT / "pro" / "pyproject.toml"
    if not pro_pyproject.is_file():
        return
    core_version = _load(CORE_ROOT / "pyproject.toml")["project"]["version"]
    pro_data = _load(pro_pyproject)
    pro_version = pro_data.get("project", {}).get("version", "")
    parsed = _parse_version(pro_version)
    if parsed is not None:
        assert parsed[0][:2] == (0, 7), f"pentool-pro must stay on the 0.7 train, got {pro_version}"
    deps = pro_data.get("project", {}).get("dependencies", [])
    for dep in deps:
        if isinstance(dep, str) and dep.startswith("pentool-core"):
            spec = dep[len("pentool-core") :].strip()
            if spec:
                _spec_allows(core_version, spec)
