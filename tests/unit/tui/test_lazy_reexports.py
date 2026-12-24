"""Static guards for the PEP 562 facades on the launch path.

`screens`, `api`, `proxy_api` and `screen_registry` resolve their public names
through a module `__getattr__` so that a launch imports only what the first
frame needs (see `pentool/tui/screens/__init__.py` and `tools/check_lazy_screens.py`
for the lazy-screen half of the same effort). The indirection has one failure
mode the app cannot show early: a mapped name that no longer exists — a renamed
class, a module that moved. That error would surface in the moment the user
opens the module, which is the worst possible place to learn about it.

So every mapping is checked here, **statically**: the target module has to
define the name it is mapped to. Static on purpose — importing the targets is
exactly what the facades exist to avoid, and doing it here would make the test
prove nothing about the launch path.
"""

from __future__ import annotations

import ast
from pathlib import Path

# Import only the root package (never the facade targets) so `pentool.__path__`
# lists the split roots from pentool-core, this repository and the PRO overlay.
import pentool

ROOT = Path(__file__).resolve().parents[3]
PRO_TREE = ROOT / "pro" / "pentool"

#: Modules that live only in the private PRO submodule. CI checks out the public
#: repository without submodules, so these targets are legitimately absent there.
PRO_ONLY_MODULES = {"pentool.tui.screens.recon.screen"}

#: (facade file, mapping attribute, value layout)
#: "name"        — the dict maps public name → module
#: "name_class"  — the dict maps public name → (module, class, …)
FACADES: tuple[tuple[str, str, str], ...] = (
    ("pentool/tui/screens/__init__.py", "_SCREEN_MODULES", "name"),
    ("pentool/api/__init__.py", "_EXPORTS", "name"),
    ("pentool/api/proxy_api.py", "_LAZY_EXPORTS", "name"),
    ("pentool/tui/screen_registry.py", "_SCREENS", "name_class"),
)


def _package_roots() -> list[Path]:
    """Directories that can own `pentool.*`, in the app's import order.

    `pentool.__path__` is extended by the core package (`pkgutil.extend_path`), so
    after the core split it contains the sibling `pentool-core/pentool`, this
    repository's `pentool` (TUI/CLI) and the PRO overlay. The explicit fallbacks
    keep resolution working when a test process changes `sys.path`.
    """
    roots: list[Path] = []
    for entry in getattr(pentool, "__path__", []):
        root = Path(entry)
        if root not in roots:
            roots.append(root)
    for fallback in (ROOT / "pentool", PRO_TREE, ROOT.parent / "pentool-core" / "pentool"):
        if fallback not in roots:
            roots.append(fallback)
    return roots


def repo_path(rel: str) -> Path | None:
    """Resolve a repo-relative path (`pentool/...`) against the split package roots."""
    parts = Path(rel).parts
    if not parts or parts[0] != "pentool":
        return None
    for base in _package_roots():
        candidate = base.joinpath(*parts[1:])
        if candidate.is_file():
            return candidate
    return None


def _facade_path(rel: str) -> Path:
    path = repo_path(rel)
    assert path is not None, f"cannot locate facade source {rel!r} via pentool.__path__"
    return path


def module_path(dotted: str) -> Path | None:
    """File that defines *dotted* (core split + PRO overlay counted, as in the app)."""
    rel = dotted.split(".")
    if not rel or rel[0] != "pentool":
        return None
    for base in _package_roots():
        candidate = base.joinpath(*rel[1:])
        if candidate.with_suffix(".py").is_file():
            return candidate.with_suffix(".py")
        if (candidate / "__init__.py").is_file():
            return candidate / "__init__.py"
    return None


def _mapping(facade: Path, attribute: str, layout: str) -> list[tuple[str, str]]:
    """[(public name, module)] read from the facade's dict literal.

    For the ``name_class`` layout the *class* name is checked, not the key: the
    key there is a module id ("proxy"), and the class it maps to is the value.
    """
    tree = ast.parse(facade.read_text(encoding="utf-8"), filename=str(facade))
    pairs: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign):
            continue
        target = node.target
        if not (isinstance(target, ast.Name) and target.id == attribute):
            continue
        assert isinstance(node.value, ast.Dict), f"{facade}: {attribute} is not a dict literal"
        for key, value in zip(node.value.keys, node.value.values):
            assert isinstance(key, ast.Constant), f"{facade}: {attribute} key is not a literal"
            if layout == "name_class":
                assert isinstance(value, ast.Tuple), f"{facade}: {attribute}[{key.value}] is not a tuple"
                module, public = value.elts[0], value.elts[1]
            else:
                module, public = value, key
            assert isinstance(module, ast.Constant) and isinstance(module.value, str)
            assert isinstance(public, ast.Constant) and isinstance(public.value, str)
            pairs.append((public.value, module.value))
    assert pairs, f"{facade}: {attribute} not found"
    return pairs


def _defined_names(path: Path) -> tuple[set[str], set[str]]:
    """(names the module exposes, names used as keys of a mapping).

    "Exposes" includes re-exports: a module that writes
    ``from pentool.modules.comparer import CompareStats`` does define
    ``CompareStats`` for anyone importing it.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    defined: set[str] = set()
    keys: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    defined.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                defined.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                defined.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.Try):
            for sub in node.body:
                if isinstance(sub, ast.Assign):
                    for target in sub.targets:
                        if isinstance(target, ast.Name):
                            defined.add(target.id)
                elif isinstance(sub, ast.ImportFrom):
                    for alias in sub.names:
                        defined.add(alias.asname or alias.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    keys.add(key.value)
        elif isinstance(node, ast.Compare):
            # `if name == "ScannerScreen"` inside the facade's __getattr__.
            left = node.left
            if isinstance(left, ast.Name) and left.id == "name":
                for comparator in node.comparators:
                    if isinstance(comparator, ast.Constant) and isinstance(comparator.value, str):
                        keys.add(comparator.value)
        elif isinstance(node, ast.Assign):
            # The facade's own `__all__` — the public surface it promises.
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "__all__" in targets and isinstance(node.value, (ast.List, ast.Tuple)):
                for element in node.value.elts:
                    if isinstance(element, ast.Constant) and isinstance(element.value, str):
                        keys.add(element.value)
    return defined, keys


def test_every_mapped_name_exists() -> None:
    problems: list[str] = []
    for rel, attribute, layout in FACADES:
        facade = _facade_path(rel)
        for public, module in _mapping(facade, attribute, layout):
            path = module_path(module)
            if path is None:
                if module in PRO_ONLY_MODULES and not PRO_TREE.is_dir():
                    continue
                problems.append(f"{rel}: {public} -> {module} не найден")
                continue
            defined, keys = _defined_names(path)
            if public in defined or public in keys:
                continue
            problems.append(f"{rel}: {public} -> {module} не определяет это имя")
    assert not problems, "ленивые реэкспорты разошлись с кодом:\n  " + "\n  ".join(problems)


def test_facades_import_their_targets_lazily() -> None:
    """A facade that imports its target at module level is not lazy at all."""
    problems: list[str] = []
    for rel, attribute, layout in FACADES:
        facade = _facade_path(rel)
        tree = ast.parse(facade.read_text(encoding="utf-8"), filename=str(facade))
        modules = {module for _public, module in _mapping(facade, attribute, layout)}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in modules and node.col_offset == 0:
                problems.append(f"{rel}:{node.lineno}: импорт {node.module} на уровне модуля")
    assert not problems, "фасад импортирует цель сразу:\n  " + "\n  ".join(problems)
