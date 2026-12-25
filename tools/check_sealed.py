#!/usr/bin/env python3
"""Test-lock gate for sealed acceptance tests.

Sealed tests live under tests/sealed/** and tests/acceptance/** and are owned by
team-test. This script enforces:

1. MANIFEST.sha256 matches every sealed file under tests/sealed/** (except README.md,
   the manifest itself, and generated Python bytecode/caches: __pycache__/, *.pyc, *.pyo).
2. A commit must not mix sealed/acceptance changes with production source
   changes (pentool/pentool/**, pentool/pro/**, pentool-backend/**).
3. In a commit range, every commit touching sealed/acceptance paths must have a
   subject starting with ``test(<task_id>): sealed`` (or a
   ``phase: test-author`` trailer).

Modes:
  python tools/check_sealed.py --write       regenerate MANIFEST.sha256
  python tools/check_sealed.py --check       manifest only (default)
  python tools/check_sealed.py --staged      manifest + staged diff rule
  python tools/check_sealed.py --range A..B  manifest + per-commit rules
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEALED = ROOT / "tests" / "sealed"
ACCEPTANCE = ROOT / "tests" / "acceptance"
MANIFEST = SEALED / "MANIFEST.sha256"
IGNORED = {"README.md", "MANIFEST.sha256"}
GENERATED_DIRS = {"__pycache__", ".pytest_cache"}
GENERATED_SUFFIXES = {".pyc", ".pyo"}
PRODUCTION_PREFIXES = ("pentool/pentool/", "pentool/pro/", "pentool-backend/")
SEALED_PREFIXES = ("pentool/tests/sealed/", "pentool/tests/acceptance/")
SUBJECT_RE = re.compile(r"^test\([^)]+\):\s*sealed\b", re.I)


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _is_generated(path: Path) -> bool:
    """Python bytecode and tool caches are generated artifacts, never sealed content."""
    if GENERATED_DIRS & set(path.parts):
        return True
    return path.suffix in GENERATED_SUFFIXES


def sealed_files() -> list[Path]:
    files: list[Path] = []
    for base in (SEALED, ACCEPTANCE):
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if path.is_file() and path.name not in IGNORED and not _is_generated(path):
                    files.append(path)
    return files


def _digest(path: Path) -> str:
    """SHA-256 of LF-normalized bytes so Windows (CRLF) and Linux (LF) checkouts agree."""
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def write_manifest() -> int:
    SEALED.mkdir(parents=True, exist_ok=True)
    lines = []
    for path in sealed_files():
        if SEALED not in path.parents:
            continue
        digest = _digest(path)
        lines.append(f"{digest}  {_rel(path)}")
    MANIFEST.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    print(f"check_sealed: manifest written — {len(lines)} file(s)")
    return 0


def check_manifest() -> list[str]:
    errors: list[str] = []
    if not MANIFEST.exists():
        if sealed_files():
            errors.append(f"{_rel(MANIFEST)} is missing (run --write)")
        return errors
    recorded: dict[str, str] = {}
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            errors.append(f"malformed manifest line: {line!r}")
            continue
        recorded[parts[1]] = parts[0]
    actual = {}
    for path in sealed_files():
        if SEALED not in path.parents:
            continue
        actual[_rel(path)] = _digest(path)
    for rel in sorted(actual):
        if rel not in recorded:
            errors.append(f"sealed file not in manifest: {rel} (run --write as test-author)")
        elif recorded[rel] != actual[rel]:
            errors.append(f"sealed file changed without manifest update: {rel}")
    for rel in sorted(recorded):
        if rel not in actual:
            errors.append(f"manifest entry has no file: {rel} (run --write)")
    return errors


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def _mixed(paths: list[str]) -> list[str]:
    sealed = [p for p in paths if p.startswith(SEALED_PREFIXES)]
    prod = [p for p in paths if p.startswith(PRODUCTION_PREFIXES)]
    if sealed and prod:
        return [f"commit mixes sealed tests and production source: {sealed[:3]} + {prod[:3]}"]
    return []


def check_staged() -> list[str]:
    errors = check_manifest()
    names = [line.strip() for line in _git("diff", "--cached", "--name-only").splitlines() if line.strip()]
    errors.extend(_mixed(names))
    return errors


def check_range(spec: str) -> list[str]:
    errors = check_manifest()
    commits = [c for c in _git("rev-list", spec).splitlines() if c.strip()]
    for commit in commits:
        paths = [p for p in _git("diff-tree", "--no-commit-id", "--name-only", "-r", commit).splitlines() if p.strip()]
        sealed_paths = [p for p in paths if p.startswith(SEALED_PREFIXES)]
        if not sealed_paths:
            continue
        errors.extend(f"{commit[:8]}: {e}" for e in _mixed(paths))
        subject = _git("log", "-1", "--format=%s%n%b", commit).splitlines()
        head = subject[0] if subject else ""
        body = "\n".join(subject[1:])
        if not SUBJECT_RE.match(head) and "phase: test-author" not in body:
            errors.append(
                f"{commit[:8]}: sealed-test commit subject must start with 'test(<task_id>): sealed' (got {head!r})"
            )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--write", action="store_true")
    group.add_argument("--check", action="store_true")
    group.add_argument("--staged", action="store_true")
    group.add_argument("--range", dest="rev_range")
    args = parser.parse_args()

    if args.write:
        return write_manifest()
    if args.staged:
        errors = check_staged()
    elif args.rev_range:
        try:
            errors = check_range(args.rev_range)
        except RuntimeError as exc:
            print(f"check_sealed: FAIL — {exc}", file=sys.stderr)
            return 1
    else:
        errors = check_manifest()

    if errors:
        print("check_sealed: FAIL", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"check_sealed: OK — {len(sealed_files())} sealed file(s), manifest consistent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
