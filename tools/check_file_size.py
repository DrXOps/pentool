#!/usr/bin/env python3
"""File-size ratchet guard for the Python tree.

Scans ``pentool/`` and, when present, ``pro/pentool/`` and freezes the current
line count of every Python file in ``tools/file_size_baseline.json``:

- a baselined file may only shrink or stay — growing it fails;
- a new file (absent from the baseline) above the hard limit (1500 lines) fails;
- files at/above the target (1200 lines) are reported as "over target";
- stale entries (file removed or now smaller) are informational and are lowered
  with ``--update`` (alias ``--write``), which is downward-only: it never raises
  a frozen size and refuses to baseline a new file above the hard limit.

Usage::

    python tools/check_file_size.py            # fail on growth / new large file
    python tools/check_file_size.py --update   # regenerate the baseline (downward only)
    python tools/check_file_size.py --list     # list files at/above the target
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "pentool"
BASELINE = Path(__file__).resolve().parent / "file_size_baseline.json"
TARGET_LINES = 1200  # soft target: files at/above are reported as "over target"
HARD_LIMIT = 1500  # hard limit for a new file absent from the baseline


def _default_packages() -> list[Path]:
    """Packages to scan: the main one and PRO (if the submodule is installed)."""
    found = [PACKAGE]
    pro_package = ROOT / "pro" / "pentool"
    if pro_package.is_dir():
        found.append(pro_package)
    return found


def scan(package_list: list[Path] | Path | None = None, root: Path = ROOT) -> dict[str, int]:
    """Return ``{relative_posix_path: line_count}`` for every Python file in the packages."""
    if package_list is None:
        targets = _default_packages()
    elif isinstance(package_list, (str, Path)):
        targets = [Path(package_list)]
    else:
        targets = list(package_list)

    base = Path(root).resolve()
    counts: dict[str, int] = {}
    for package in targets:
        package_dir = Path(package)
        if not package_dir.is_dir():
            continue
        for path in sorted(package_dir.rglob("*.py")):
            rel = path.resolve().relative_to(base).as_posix()
            counts[rel] = len(path.read_text(encoding="utf-8").splitlines())
    return counts


def load_baseline() -> dict[str, int]:
    if not BASELINE.is_file():
        return {}
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def evaluate(current: dict[str, int], baseline: dict[str, int]) -> dict[str, list[Any]]:
    """Classify files: grown / new_large / noisy (new, over target) / stale."""
    grown: list[tuple[str, int, int, int]] = []
    new_large: list[tuple[str, int]] = []
    noisy: list[tuple[str, int]] = []
    stale: list[tuple[str, int, int | None]] = []

    for path, count in sorted(current.items()):
        if path in baseline:
            frozen = int(baseline[path])
            if count > frozen:
                grown.append((path, count, frozen, count - frozen))
        elif count > HARD_LIMIT:
            new_large.append((path, count))
        elif count >= TARGET_LINES:
            noisy.append((path, count))

    for path, frozen in sorted(baseline.items()):
        now = current.get(path)
        if now is None or now < int(frozen):
            stale.append((path, int(frozen), now))

    return {"grown": grown, "new_large": new_large, "noisy": noisy, "stale": stale}


def merge_baseline(
    current: dict[str, int], baseline: dict[str, int], *, initial: bool = False
) -> tuple[dict[str, int], list[tuple[str, int]]]:
    """Merge a fresh baseline: initial freeze, then downward-only.

    The very first run (no baseline file yet) freezes today's sizes as-is,
    including the existing monoliths. Every later run never raises a frozen
    size and blocks a new file above the hard limit.
    """
    if initial:
        merged = {path: count for path, count in current.items() if count}
        return merged, []
    merged: dict[str, int] = {}
    blocked: list[tuple[str, int]] = []
    for path in sorted(set(current) | set(baseline)):
        count = current.get(path, 0)
        if path in baseline:
            merged[path] = min(count, int(baseline[path]))
        elif count > HARD_LIMIT:
            blocked.append((path, count))
        else:
            merged[path] = count
    merged = {path: count for path, count in merged.items() if count}
    return merged, blocked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="File-size ratchet guard (no Python file may grow).")
    parser.add_argument(
        "--update",
        "--write",
        dest="update",
        action="store_true",
        help="rewrite the baseline downward only (never raises a frozen size)",
    )
    parser.add_argument("--list", action="store_true", help="list every file at/above the target line count")
    args = parser.parse_args(argv)

    current = scan()
    has_baseline = BASELINE.is_file()
    baseline = load_baseline()

    if args.list:
        for path, count in sorted(current.items(), key=lambda kv: (-kv[1], kv[0])):
            if count >= TARGET_LINES:
                frozen = baseline.get(path)
                frozen_note = f"baseline {frozen}" if frozen is not None else "not baselined"
                print(f"{path}: {count} lines ({frozen_note})")
        over = sum(1 for count in current.values() if count >= TARGET_LINES)
        print(f"check_file_size: {len(current)} files, {over} at/above target {TARGET_LINES}")
        return 0

    if args.update:
        merged, blocked = merge_baseline(current, baseline, initial=not has_baseline)
        if blocked:
            print(
                f"check_file_size: FAIL — new file(s) above the hard limit {HARD_LIMIT} cannot be baselined:",
                file=sys.stderr,
            )
            for path, count in blocked:
                print(f"  {path}: {count} lines (hard limit {HARD_LIMIT})", file=sys.stderr)
            return 1
        BASELINE.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        print(f"check_file_size: baseline written — {len(merged)} files frozen (downward only)")
        return 0

    result = evaluate(current, baseline)
    if result["grown"] or result["new_large"]:
        print(
            "check_file_size: FAIL — Python file(s) exceed the frozen size (a file may only shrink or stay):",
            file=sys.stderr,
        )
        for path, count, frozen, delta in result["grown"]:
            print(f"  {path}: {count} lines, baseline {frozen} (+{delta})", file=sys.stderr)
        for path, count in result["new_large"]:
            print(f"  {path}: {count} lines — new large file above the hard limit {HARD_LIMIT}", file=sys.stderr)
        print(
            "Split the file or revert the growth; the baseline is never raised. Run --update to lower stale entries.",
            file=sys.stderr,
        )
        return 1

    over = sum(1 for count in current.values() if count >= TARGET_LINES)
    stale_note = f" ({len(result['stale'])} stale baseline entries; run --update to lower)" if result["stale"] else ""
    print(f"check_file_size: OK — {len(current)} files, {over} over target (baseline frozen){stale_note}")
    for path, count in result["noisy"]:
        print(f"  note: new file {path} is {count} lines (soft target {TARGET_LINES})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
