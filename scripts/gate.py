#!/usr/bin/env python3
"""Single ordered gate runner for the Pentool repository.

Usage (from anywhere; the script locates the repo root):

    python scripts/gate.py                     # all stages, fail on first failing stage? no: run all
    python scripts/gate.py --only guards       # one or more comma-separated stages
    python scripts/gate.py --skip build        # exclude stages
    python scripts/gate.py --list              # print stage names
    python scripts/gate.py --dry-run           # print commands without running
    python scripts/gate.py --python <path>     # interpreter for pytest/mypy/ruff

Stages, in order:
    guards      repository guards, test-assertion anti-slop, version carriers,
                sealed-test manifest
    lint        ruff check + ruff format --check
    typecheck   mypy ratchet against tools/mypy_baseline.json
    unit        pytest tests/unit
    integration pytest tests/integration
    e2e         pytest tests/e2e
    qa          pytest tests/qa
    mutation    pilot placeholder (advisory until mutmut is configured)
    build       uv build (or python -m build)

The gate is intentionally explicit: a failing stage is reported and the process
exits non-zero. It does not weaken tests or skip failures automatically.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAGES = ["guards", "lint", "typecheck", "unit", "integration", "e2e", "qa", "mutation", "build"]

GUARD_COMMANDS: list[list[str]] = [
    ["tools/check_layers.py"],
    ["tools/check_broad_except.py"],
    ["tools/check_silent_except.py"],
    ["tools/check_logging_policy.py"],
    ["tools/check_mixin_surface.py"],
    ["tools/check_tui_css.py"],
    ["tools/check_lazy_screens.py"],
    ["tools/check_english_comments.py"],
    ["tools/check_file_size.py"],
    ["tools/check_docs.py"],
    ["tools/verify_facts.py"],
    ["tools/check_test_assertions.py"],
    ["tools/check_versions.py"],
    ["tools/check_sealed.py", "--check"],
]

PYTEST_STAGE_DIRS = {
    "unit": "tests/unit",
    "integration": "tests/integration",
    "e2e": "tests/e2e",
    "qa": "tests/qa",
}


def default_python() -> str:
    env = os.environ.get("PENTOOL_PYTHON")
    if env:
        return env
    win = ROOT.parent / ".venv-win" / "Scripts" / "python.exe"
    if win.is_file():
        return str(win)
    return sys.executable


def base_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    paths = [str(ROOT)]
    devops = ROOT / "develop" / "devops"
    if devops.is_dir():
        paths.append(str(devops))
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    return env


def run(
    cmd: list[str], *, capture: bool = False, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    if not capture:
        print("+", " ".join(cmd), flush=True)
    return subprocess.run(
        cmd,
        cwd=ROOT,
        env=env or base_env(),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=capture,
    )


def pytest_cmd(python: str, path: str) -> list[str]:
    cmd = [python, "-m", "pytest", path, "-q", "--no-header", "-p", "no:cacheprovider"]
    if (ROOT / "develop" / "devops" / "pytest_tmp_777.py").is_file():
        cmd += ["-p", "pytest_tmp_777"]
    return cmd


def stage_guards(python: str, dry: bool) -> bool:
    ok = True
    for args in GUARD_COMMANDS:
        cmd = [python, *args]
        if dry:
            print("+", " ".join(cmd))
            continue
        proc = run(cmd)
        if proc.returncode != 0:
            print(f"gate: guard failed: {' '.join(args)} (exit {proc.returncode})", file=sys.stderr)
            ok = False
    return ok


def stage_lint(python: str, dry: bool) -> bool:
    commands = [
        [python, "-m", "ruff", "check", "pentool", "tests", "tools", "scripts"],
        [python, "-m", "ruff", "format", "--check", "pentool", "tests", "tools", "scripts"],
    ]
    ok = True
    for cmd in commands:
        if dry:
            print("+", " ".join(cmd))
            continue
        proc = run(cmd)
        if proc.returncode != 0:
            print(f"gate: lint failed (exit {proc.returncode})", file=sys.stderr)
            ok = False
    return ok


def stage_typecheck(python: str, dry: bool) -> bool:
    baseline_file = ROOT / "tools" / "mypy_baseline.json"
    cmd = [python, "-m", "mypy", "pentool"]
    if dry:
        print("+", " ".join(cmd))
        return True
    proc = run(cmd, capture=True)
    output = (proc.stdout or "") + (proc.stderr or "")
    import re

    match = re.search(r"Found (\d+) errors? in", output)
    if match is None:
        if proc.returncode == 0:
            print("gate: mypy — no errors")
            return True
        print(output[-2000:], file=sys.stderr)
        print("gate: mypy failed without a parsable error count", file=sys.stderr)
        return False
    count = int(match.group(1))
    if not baseline_file.exists():
        print(f"gate: mypy — {count} errors, baseline file missing: {baseline_file}", file=sys.stderr)
        return False
    baseline = int(json.loads(baseline_file.read_text(encoding="utf-8")).get("errors", 0))
    if count > baseline:
        print(output[-2000:], file=sys.stderr)
        print(f"gate: mypy ratchet FAIL — {count} errors > baseline {baseline}", file=sys.stderr)
        return False
    note = f" ({baseline - count} below baseline)" if count < baseline else ""
    print(f"gate: mypy ratchet OK — {count} errors (baseline {baseline}){note}")
    return True


def stage_pytest(python: str, stage: str, dry: bool) -> bool:
    cmd = pytest_cmd(python, PYTEST_STAGE_DIRS[stage])
    if dry:
        print("+", " ".join(cmd))
        return True
    proc = run(cmd)
    return proc.returncode == 0


def stage_mutation(python: str, dry: bool) -> bool:
    # Pilot placeholder: mutmut/cosmic-ray are not wired yet. The stage is
    # advisory and never blocks until the pilot defines the changed-module scope.
    print("gate: mutation — pilot not configured yet (advisory, skipped)")
    return True


def stage_build(python: str, dry: bool) -> bool:
    uv = shutil.which("uv")
    if uv:
        cmd = [uv, "build"]
    else:
        cmd = [python, "-m", "build"]
    if dry:
        print("+", " ".join(cmd))
        return True
    proc = run(cmd)
    return proc.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help="comma-separated stages to run")
    parser.add_argument("--skip", help="comma-separated stages to skip")
    parser.add_argument("--python", default=default_python(), help="interpreter for pytest/mypy/ruff")
    parser.add_argument("--list", action="store_true", help="list stage names and exit")
    parser.add_argument("--dry-run", action="store_true", help="print commands without running them")
    args = parser.parse_args()

    if args.list:
        print("\n".join(STAGES))
        return 0

    only = [s.strip() for s in args.only.split(",")] if args.only else None
    skip = {s.strip() for s in args.skip.split(",")} if args.skip else set()
    selected = [s for s in STAGES if (only is None or s in only) and s not in skip]
    unknown = (set(only or []) | skip) - set(STAGES)
    if unknown:
        print(f"gate: unknown stage(s): {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    if not selected:
        print("gate: no stages selected", file=sys.stderr)
        return 2

    results: dict[str, bool] = {}
    for stage in selected:
        print(f"\n=== gate: {stage} ===", flush=True)
        if stage == "guards":
            ok = stage_guards(args.python, args.dry_run)
        elif stage == "lint":
            ok = stage_lint(args.python, args.dry_run)
        elif stage == "typecheck":
            ok = stage_typecheck(args.python, args.dry_run)
        elif stage in PYTEST_STAGE_DIRS:
            ok = stage_pytest(args.python, stage, args.dry_run)
        elif stage == "mutation":
            ok = stage_mutation(args.python, args.dry_run)
        elif stage == "build":
            ok = stage_build(args.python, args.dry_run)
        else:  # pragma: no cover - selected is filtered by STAGES
            ok = False
        results[stage] = ok

    print("\n=== gate summary ===")
    for stage in selected:
        label = "DRY-RUN" if args.dry_run else ("PASS" if results[stage] else "FAIL")
        print(f"  {label}  {stage}")
    if args.dry_run:
        return 0
    failed = [s for s in selected if not results[s]]
    if failed:
        print(f"gate: FAIL — {', '.join(failed)}", file=sys.stderr)
        return 1
    print("gate: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
