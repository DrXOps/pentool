#!/usr/bin/env python3
"""Coverage ratchet guard: overall and per-package line-coverage floors.

Reads a coverage.py JSON report (``coverage json`` / pytest-cov) and compares
the overall percentage and each top-level package's percentage against the
floors frozen in ``tools/coverage_baseline.json``:

- the overall percentage must not drop below the overall floor;
- each package present in the baseline must not drop below its floor;
- packages missing from the report or new packages absent from the baseline
  are reported as informational (not a failure);
- ``--update`` rewrites the baseline downward only: a floor is never raised
  (it becomes ``min(old_floor, measured_rounded_down_to_0.5)``).

Package grouping: the top-level directory after ``pentool/`` in the file path
(``pentool/tui/...`` -> ``tui``; ``pentool/__init__.py`` -> ``(root)``).
Files outside a ``pentool/`` tree are ignored.

Usage::

    python tools/check_coverage.py --report .coord-run/cov-all.json
    python tools/check_coverage.py --report cov.json --update
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).resolve().parent / "coverage_baseline.json"
DEFAULT_REPORT = ROOT / ".coord-run" / "cov-all.json"


def _round_down_half(value: float) -> float:
    """Round a percentage down to the nearest 0.5 (floors never round up)."""
    return math.floor(value * 2) / 2


def _package_of(path: str) -> str | None:
    """Top-level package after ``pentool/``; None when the path is not under it."""
    norm = path.replace("\\", "/")
    marker = "pentool/"
    idx = norm.find(marker)
    if idx == -1:
        return None
    rest = norm[idx + len(marker) :]
    parts = rest.split("/")
    if len(parts) > 1:
        return parts[0]
    return "(root)"


def _load_report(report_path: Path) -> dict:
    try:
        return json.loads(report_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit(f"check_coverage: cannot read report {report_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(f"check_coverage: report is not valid JSON {report_path}: {exc}") from exc


def _load_baseline() -> dict:
    if not BASELINE.is_file():
        return {"overall": 0.0, "packages": {}}
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def measure(report: dict) -> tuple[float, dict[str, float], int]:
    """Return (overall_percent, {package: percent}, skipped_files)."""
    totals = report.get("totals") or {}
    covered = int(totals.get("covered_lines", 0) or 0)
    statements = int(totals.get("num_statements", 0) or 0)
    if statements:
        overall = covered / statements * 100.0
    else:
        overall = float(totals.get("percent_covered", 0.0) or 0.0)

    agg: dict[str, list[int]] = {}
    skipped = 0
    for path, info in (report.get("files") or {}).items():
        package = _package_of(path)
        if package is None:
            skipped += 1
            continue
        summary = (info or {}).get("summary") or {}
        agg.setdefault(package, [0, 0])
        agg[package][0] += int(summary.get("covered_lines", 0) or 0)
        agg[package][1] += int(summary.get("num_statements", 0) or 0)

    packages: dict[str, float] = {}
    for package, (pkg_covered, pkg_statements) in agg.items():
        if pkg_statements:
            packages[package] = pkg_covered / pkg_statements * 100.0
    return overall, packages, skipped


def evaluate(overall: float, packages: dict[str, float], baseline: dict) -> tuple[list[str], list[str]]:
    """Return (failures, notes) comparing measured coverage against baseline floors."""
    failures: list[str] = []
    notes: list[str] = []
    overall_floor = float(baseline.get("overall", 0.0))
    if overall < overall_floor - 1e-9:
        delta = overall - overall_floor
        failures.append(f"overall: {overall:.2f}% < floor {overall_floor:.2f}% ({delta:+.2f} pts)")

    floors: dict[str, float] = baseline.get("packages") or {}
    for package, floor in sorted(floors.items()):
        if package not in packages:
            notes.append(f"package {package!r} is in the baseline but absent from the report")
            continue
        actual = packages[package]
        if actual < float(floor) - 1e-9:
            delta = actual - float(floor)
            failures.append(f"pentool/{package}: {actual:.2f}% < floor {float(floor):.2f}% ({delta:+.2f} pts)")
    for package in sorted(packages):
        if package not in floors:
            notes.append(f"new package {package!r} is not in the baseline (no floor checked)")
    return failures, notes


def merge_baseline(overall: float, packages: dict[str, float], baseline: dict) -> dict:
    """Downward-only merge: a floor never rises above its existing value."""
    merged_packages: dict[str, float] = {}
    floors: dict[str, float] = baseline.get("packages") or {}
    for package, floor in sorted(floors.items()):
        if package in packages:
            merged_packages[package] = min(float(floor), _round_down_half(packages[package]))
        else:
            merged_packages[package] = float(floor)
    for package, actual in sorted(packages.items()):
        if package not in merged_packages:
            merged_packages[package] = _round_down_half(actual)
    old_overall = float(baseline.get("overall", overall))
    return {
        "overall": min(old_overall, _round_down_half(overall)),
        "packages": merged_packages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Coverage ratchet guard (overall + per-package floors).")
    parser.add_argument(
        "--report",
        default=None,
        help="coverage.py JSON report path (default: .coord-run/cov-all.json)",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="rewrite the baseline downward only (never raises a floor)",
    )
    args = parser.parse_args(argv)

    report_path = Path(args.report) if args.report else DEFAULT_REPORT
    report = _load_report(report_path)
    overall, packages, skipped = measure(report)
    baseline = _load_baseline()

    if args.update:
        merged = merge_baseline(overall, packages, baseline)
        BASELINE.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        print(
            f"check_coverage: baseline written — overall floor {merged['overall']:.1f}%, "
            f"{len(merged['packages'])} package floors"
        )
        return 0

    failures, notes = evaluate(overall, packages, baseline)
    if skipped:
        notes.append(f"{skipped} file(s) outside a pentool/ tree ignored")
    if failures:
        print("check_coverage: FAIL — coverage below the frozen floor:", file=sys.stderr)
        for item in failures:
            print(f"  {item}", file=sys.stderr)
        print("Add tests for the uncovered lines; the baseline floors are never raised.", file=sys.stderr)
        return 1

    overall_floor = float(baseline.get("overall", 0.0))
    print(f"check_coverage: OK — overall {overall:.2f}% (floor {overall_floor:.2f}%), {len(packages)} packages checked")
    for note in notes:
        print(f"  note: {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
