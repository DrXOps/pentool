#!/usr/bin/env python3
"""Anti-slop gate: reject new test functions without a meaningful assertion.

A test function counts as meaningful when its body contains at least one of:
- an ``assert`` statement with a non-constant condition;
- a call whose name/attribute mentions raises, warns, fail, or assert_
  (pytest.raises, pytest.warns, mock.assert_called_once, unittest assert*).

Existing violations are frozen in ``tools/no_assert_baseline.json``. New ones
fail; stale baseline entries are reported for cleanup. Run with ``--write`` to
regenerate the baseline after fixing or intentionally adding a test.

Usage: python tools/check_test_assertions.py [--write]
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
BASELINE = Path(__file__).resolve().parent / "no_assert_baseline.json"


def _is_constant_true(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and bool(node.value) is True


def _meaningful_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        name = func.id
    elif isinstance(func, ast.Attribute):
        name = func.attr
    else:
        name = ""
    low = name.lower()
    return (
        "raises" in low
        or "warns" in low
        or low in {"fail", "assert_", "asserttrue", "assertfalse"}
        or low.startswith("assert")
    )


def _is_meaningful(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(func):
        if isinstance(node, ast.Assert) and not _is_constant_true(node.test):
            return True
        if isinstance(node, ast.Call) and _meaningful_call(node):
            return True
    return False


def scan() -> tuple[list[str], list[str]]:
    bad: list[str] = []
    parse_errors: list[str] = []
    for path in sorted(TESTS.rglob("test_*.py")):
        rel = path.relative_to(ROOT).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except SyntaxError as exc:
            parse_errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                if not _is_meaningful(node):
                    bad.append(f"{rel}::{node.name}")
    return sorted(bad), parse_errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write the current list as the baseline")
    args = parser.parse_args()

    current, parse_errors = scan()
    if parse_errors:
        print("check_test_assertions: FAIL — test files that cannot be parsed:", file=sys.stderr)
        for item in parse_errors:
            print(f"  - {item}", file=sys.stderr)
        return 1
    if args.write:
        BASELINE.write_text(json.dumps({"known": current}, indent=2) + "\n", encoding="utf-8")
        print(f"check_test_assertions: baseline written — {len(current)} known no-assert tests")
        return 0

    known = set()
    if BASELINE.exists():
        known = set(json.loads(BASELINE.read_text(encoding="utf-8")).get("known", []))
    new = [item for item in current if item not in known]
    stale = sorted(known - set(current))
    if new:
        print("check_test_assertions: FAIL — new test functions without a meaningful assertion:", file=sys.stderr)
        for item in new:
            print(f"  - {item}", file=sys.stderr)
        print("Add an observable assertion (assert/raises/warns/assert_called*) or justify the test.", file=sys.stderr)
        return 1
    note = f" ({len(stale)} stale baseline entries; run --write to shrink)" if stale else ""
    print(f"check_test_assertions: OK — {len(current)} known no-assert tests, 0 new{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
