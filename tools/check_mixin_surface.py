#!/usr/bin/env python3
"""Guard: a mixin's `self.<helper>` must exist on the class that inherits it (BUG-45).

Why this exists
---------------
`ScannerScreen` called `self.notify_user()` / `self.err()` from
`RequestContextMenuMixin`, but `NotifyMixin` was not in its MRO, so the TUI crashed with
`AttributeError` only when a context-menu item was clicked — inside `except` branches and
rare paths no happy-path test reaches.

The contract: a class in `tui/mixins/` may call `self.<attr>` only if the concrete host
that inherits the mixin supplies `<attr>` itself (a method, property or instance field on
its MRO). The mixin is never mounted alone, so checking the mixin's own MRO is useless —
the check runs on the leaf host classes.

What it checks
--------------
1. Collect every class under `tui/` and `pro/pentool/tui/` from the AST: its bases, the
   attrs it *defines* (`def` methods, properties, class-level and `self.<x> = ...`
   assignments in any method), and the `self.<attr>` accesses it makes.
2. "Contract attrs" = attrs defined by classes in `tui/mixins/` — the helpers a mixin
   expects from its host (`err`, `notify_user`, `_send_to_decoder`, ...).
3. For every leaf host class (not a base of another pentool class), every `self.<attr>`
   access in it or in any class of its pentool MRO that names a contract attr must be
   provided by that same MRO. Anything Textual/DOM supplies is out of scope by
   construction: those names are not defined in `tui/mixins/`.

Exit codes: 0 — clean, 1 — findings.

Usage::

    python tools/check_mixin_surface.py           # check (exit 1 on findings)
    python tools/check_mixin_surface.py --list    # print every finding
"""

from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Where the TUI lives. PRO is optional: the submodule may be absent in CI.
TARGETS = [ROOT / "pentool" / "tui", ROOT / "pro" / "pentool" / "tui"]

#: Folder whose classes define the mixin → host contract.
MIXIN_DIR_NAME = "mixins"

#: Textual/DOM API names a widget may call on `self` without any pentool class defining
#: them. Built from the installed Textual at runtime; the static fallback covers a bare
#: checkout where Textual cannot be imported (the guard must never fail on its own).
_FALLBACK_TEXTUAL_API = frozenset(
    {
        "notify",
        "app",
        "screen",
        "query_one",
        "query",
        "mount",
        "remove",
        "refresh",
        "set_interval",
        "set_timer",
        "call_after_refresh",
        "call_later",
        "call_next",
        "run_worker",
        "post_message",
        "workers",
        "id",
        "classes",
        "styles",
        "display",
        "visible",
        "can_focus",
        "focus",
        "blur",
        "has_focus",
        "parent",
        "children",
        "is_mounted",
        "dismiss",
        "action_dismiss",
        "scroll_to",
        "scroll_end",
        "scroll_home",
        "add_class",
        "remove_class",
        "set_class",
        "toggle_class",
        "has_class",
        "get_child_by_id",
        "get_widget_by_id",
        "query_exactly_one",
    }
)


def _textual_api() -> frozenset[str]:
    """Names Textual itself gives every Widget/App — not a pentool contract."""
    names: set[str] = set(_FALLBACK_TEXTUAL_API)
    try:
        from textual.app import App
        from textual.widget import Widget
    except Exception:  # pragma: no cover - bare checkout
        return frozenset(names)
    for cls in (Widget, App):
        for base in cls.__mro__:
            names |= {n for n in vars(base) if not n.startswith("__")}
    return frozenset(names)


@dataclass
class _ClassInfo:
    name: str
    module: str
    path: Path
    line: int
    bases: list[str] = field(default_factory=list)
    defined: set[str] = field(default_factory=set)
    accessed: set[str] = field(default_factory=set)
    in_mixin_module: bool = False


def _module_name(path: Path, root: Path) -> str:
    rel = path.relative_to(root).with_suffix("")
    return ".".join(rel.parts)


def _bases(node: ast.ClassDef) -> list[str]:
    names: list[str] = []
    for base in node.bases:
        if isinstance(base, ast.Name):
            names.append(base.id)
        elif isinstance(base, ast.Attribute):
            names.append(base.attr)
        elif isinstance(base, ast.Subscript) and isinstance(base.value, (ast.Name, ast.Attribute)):
            names.append(base.value.id if isinstance(base.value, ast.Name) else base.value.attr)
    return names


def _self_attrs(node: ast.AST) -> set[str]:
    """Names touched as `self.<attr>` anywhere inside *node* (reads, calls, writes)."""
    found: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self":
            found.add(n.attr)
    return found


def _defined_attrs(node: ast.ClassDef) -> set[str]:
    """Attrs the class body itself defines (methods, properties, assignments)."""
    defined: set[str] = set()
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.add(item.name)
        elif isinstance(item, ast.Assign):
            for target in item.targets:
                if isinstance(target, ast.Name):
                    defined.add(target.id)
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            defined.add(item.target.id)
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.add(item.name)
    return defined


def _instance_attrs(node: ast.ClassDef) -> set[str]:
    """Attrs assigned to `self.<x> = ...` in any method of the class."""
    found: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "self"
                ):
                    found.add(target.attr)
    return found


def collect(roots: list[Path]) -> list[_ClassInfo]:
    """Parse every Python file under *roots* and return the classes found."""
    classes: list[_ClassInfo] = []
    for root in roots:
        if not root.exists():
            continue
        # The package root is the folder that holds `pentool`/`pro`; relative module names
        # are only used for messages, so the file stem's parent chain is enough.
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except SyntaxError as exc:  # pragma: no cover - broken file, not our job
                print(f"  ! SyntaxError in {path}: {exc}", file=sys.stderr)
                continue
            in_mixin = MIXIN_DIR_NAME in path.parts
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                info = _ClassInfo(
                    name=node.name,
                    module=path.stem,
                    path=path,
                    line=node.lineno,
                    bases=_bases(node),
                    defined=_defined_attrs(node) | _instance_attrs(node),
                    accessed=_self_attrs(node),
                    in_mixin_module=in_mixin,
                )
                classes.append(info)
    return classes


def contract_attrs(classes: list[_ClassInfo]) -> set[str]:
    """Attrs a mixin expects its host to supply (defined by any class in `tui/mixins/`).

    Textual's own API (`notify`, `app`, `query_one`, ...) is not a pentool contract: a
    widget may call it on `self` whether or not a mixin names the same method.
    """
    textual = _textual_api()
    attrs: set[str] = set()
    for info in classes:
        if info.in_mixin_module:
            attrs |= {a for a in info.defined if a not in textual}
    return attrs


def scan(roots: list[Path] | None = None) -> list[tuple[str, int, str]]:
    """Return `(file, line, message)` findings for the mixin → host contract."""
    roots = roots or TARGETS
    classes = collect(roots)
    by_name: dict[str, list[_ClassInfo]] = {}
    for info in classes:
        by_name.setdefault(info.name, []).append(info)
    contract = contract_attrs(classes)
    base_names = {b for info in classes for b in info.bases}

    def mro_chain(info: _ClassInfo, seen: set[str] | None = None) -> list[_ClassInfo]:
        """The class plus its pentool ancestors, resolved by base name."""
        seen = seen if seen is not None else set()
        if info.name in seen:
            return []
        seen.add(info.name)
        chain = [info]
        for base in info.bases:
            for parent in by_name.get(base, []):
                chain.extend(mro_chain(parent, seen))
        return chain

    findings: list[tuple[str, int, str]] = []
    for info in classes:
        if info.name in base_names:
            continue  # a base class; its hosts are checked one level below
        if info.in_mixin_module:
            continue  # mixins are only ever used through a host
        chain = mro_chain(info)
        provided: set[str] = set()
        used: dict[str, set[str]] = {}
        for item in chain:
            provided |= item.defined
            for attr in item.accessed:
                if attr in contract:
                    used.setdefault(attr, set()).add(item.name)
        missing = sorted(attr for attr in used if attr not in provided)
        if missing:
            findings.append(
                (
                    str(info.path),
                    info.line,
                    f"{info.name} calls self.{', self.'.join(missing)} from its mixins "
                    "but inherits no class that defines them",
                )
            )
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="print every finding")
    args = parser.parse_args()

    findings = scan()
    if findings:
        for path, line, message in findings:
            print(f"  x {path}:{line}: {message}")
        print(f"check_mixin_surface: {len(findings)} finding(s)")
        return 1
    if args.list:
        print("check_mixin_surface: no findings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
