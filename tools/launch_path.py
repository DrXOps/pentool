"""What the TUI imports before its first frame — measured statically.

Every launch pays for the modules imported on the way to the first paint, and
only Dashboard is on screen at that moment. On 2026-12-01 the launch path pulled
121 modules of this package (1.5 MiB of source) plus `pyarrow`,
`textual_fastdatatable`, `aiohttp` and `cryptography`, because the screens
package, the screen registry, the API facade and `api/proxy_api` imported their
whole world at module level. On a checkout that lives on a filesystem mounted
from the host (`/mnt/d` under WSL, where `.venv` also sits) every one of those
files is a 9p round-trip, which is exactly the difference between a launch that
feels instant and one that does not.

The fix was to make those four places resolve names on demand (PEP 562); this
tool measures the result and is the single implementation behind two guards:

* `tests/unit/tui/test_startup_import_graph.py` — the CI/test gate;
* the `tui.launch_path` fact — the line in `develop/state.md`.

Static (AST) on purpose: importing the app here would import everything and
prove nothing. Run it directly for the numbers:

    python tools/launch_path.py
    python tools/launch_path.py --why pyarrow
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_ROOTS = (ROOT / "pentool", ROOT / "pro" / "pentool")

#: What the app imports on the way to the first frame.
ROOTS = ("pentool.tui.app", "pentool.__main__")

#: Packages that must not be paid for before the first frame.
FORBIDDEN = (
    # PRO scanner engine — mounted only when the user opens Scanner.
    "pentool.tui.screens.scanner.screen",
    "pentool.modules.scanner",
    # Table engines and the in-process proxy stack (daemon engine by default).
    "pyarrow",
    "textual_fastdatatable",
    "aiohttp",
    "cryptography",
    # Screens that are opened on demand.
    "pentool.tui.screens.intruder.screen",
    "pentool.modules.intruder",
)

#: The launch path measured 51 modules when the lazy facades landed; the budget
#: leaves room for honest growth but stays far below the 121 an eager import costs.
MODULE_BUDGET = 70


def module_file(name: str) -> Path | None:
    """File that defines *name* in either package root (the PRO overlay counts)."""
    rel = name.split(".")
    for base in PKG_ROOTS:
        candidate = base.joinpath(*rel[1:])
        if candidate.with_suffix(".py").is_file():
            return candidate.with_suffix(".py")
        if (candidate / "__init__.py").is_file():
            return candidate / "__init__.py"
    return None


def import_time_imports(tree: ast.Module) -> list[str]:
    """Modules imported at import time — module body minus function/class bodies.

    `from pkg import sub` also yields `pkg.sub`: that is the form most of this
    codebase uses, and a walker that ignores it under-reports by half (measured:
    27 versus 51 modules on the same tree). `TYPE_CHECKING` blocks are skipped —
    with `from __future__ import annotations` they never run.
    """
    found: list[str] = []
    stack = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
            continue
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue  # relative imports in this tree are all intra-package
            if node.module:
                found.append(node.module)
                found.extend(f"{node.module}.{alias.name}" for alias in node.names)
        for field in ("body", "orelse", "finalbody"):
            sub = getattr(node, field, None)
            if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                stack.extend(sub)
        for handler in getattr(node, "handlers", []) or []:
            handler_body = handler.body
            if handler_body:
                stack.extend(handler_body)
    return found


def _redirects() -> dict[str, str]:
    """`pentool.tui.screens.X` → the module the PEP 562 facade imports for X.

    Without this the walker stops at the package (`from pentool.tui.screens import
    ProxyScreen` names no real module) and reports a launch path that is far
    smaller than the one the interpreter actually walks.
    """
    redirects: dict[str, str] = {}
    for rel, attribute in (
        ("pentool/tui/screens/__init__.py", "_SCREEN_MODULES"),
        ("pentool/tui/screen_registry.py", "_SCREENS"),
    ):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.AnnAssign):
                continue
            target = node.target
            if not (isinstance(target, ast.Name) and target.id == attribute):
                continue
            if not isinstance(node.value, ast.Dict):
                continue
            for key, value in zip(node.value.keys, node.value.values):
                if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                    continue
                if not key.value[:1].isupper():
                    continue  # registry keys are module ids, not importable names
                module = value.elts[0] if isinstance(value, ast.Tuple) else value
                if isinstance(module, ast.Constant) and isinstance(module.value, str):
                    redirects[f"pentool.tui.screens.{key.value}"] = module.value
    return redirects


def imported_on_launch() -> set[str]:
    """Every resolvable module name the launch path touches, package or not."""
    redirects = _redirects()
    seen: set[str] = set()
    queue = list(ROOTS)
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        path = module_file(name)
        if path is None:
            continue
        seen.add(name)
        for raw in import_time_imports(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            module = redirects.get(raw, raw)
            if module.split(".")[0] == "pentool":
                if module_file(module) is not None:
                    queue.append(module)
            else:
                seen.add(module)
    return seen


def forbidden_on_launch() -> list[str]:
    """FORBIDDEN entries that came back onto the launch path."""
    imported = imported_on_launch()
    return sorted(name for name in FORBIDDEN if name in imported)


def internal_modules() -> set[str]:
    """Package modules on the launch path (the number the budget bounds)."""
    return {name for name in imported_on_launch() if name.startswith("pentool.")}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    imported = imported_on_launch()
    internal = internal_modules()
    # Top-level names only: `from textual.app import App` yields both, and the
    # interesting unit is the package that has to be read from disk.
    external = sorted({name.split(".")[0] for name in imported if not name.startswith("pentool")})
    print(f"launch path: {len(internal)} package modules (budget {MODULE_BUDGET})")
    print(f"external packages: {', '.join(external)}")
    forbidden = forbidden_on_launch()
    if "--why" in args:
        target = args[args.index("--why") + 1]
        print(f"{target!r}: reached={target in imported}")
    if forbidden:
        print(f"FAIL: forbidden on the launch path: {', '.join(forbidden)}", file=sys.stderr)
        return 1
    if len(internal) > MODULE_BUDGET:
        print(f"FAIL: {len(internal)} modules over the {MODULE_BUDGET} budget", file=sys.stderr)
        return 1
    print("OK — the launch path carries only what the first frame needs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
