"""`pentool update` — check GitHub releases and upgrade the installed package."""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import click

from pentool.core.updater import UpdateInfo, check_update_sync

MANUAL_HINTS = (
    "Manual upgrade options:\n"
    "  uv tool upgrade pentool        # installed with `uv tool install`\n"
    "  pipx upgrade pentool          # installed with pipx\n"
    "  pip install --upgrade pentool # pip / pip venv\n"
    "  uv pip install --upgrade --python <python> pentool  # uv venv without pip"
)


@dataclass(frozen=True)
class UpgradePlan:
    """How to upgrade the current installation."""

    kind: str
    command: tuple[str, ...]


def _run_probe(command: list[str], timeout: float = 20.0) -> bool:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def detect_upgrade_plan(
    prefix: str | Path | None = None,
    executable: str | None = None,
    which=shutil.which,
) -> UpgradePlan | None:
    """Pick the upgrade command that matches how Pentool is installed."""
    prefix_path = Path(prefix or sys.prefix)
    parts = {part.lower() for part in prefix_path.parts}
    exe = executable or sys.executable

    if "uv" in parts and "tools" in parts:
        uv = which("uv")
        if uv:
            return UpgradePlan("uv tool", (uv, "tool", "upgrade", "pentool"))
    if "pipx" in parts and "venvs" in parts:
        pipx = which("pipx")
        if pipx:
            return UpgradePlan("pipx", (pipx, "upgrade", "pentool"))

    if _run_probe([exe, "-m", "pip", "--version"]):
        return UpgradePlan("pip", (exe, "-m", "pip", "install", "--upgrade", "pentool"))

    uv = which("uv")
    if uv:
        # uv-created venvs do not ship pip; `uv pip` targets this interpreter directly.
        return UpgradePlan("uv pip", (uv, "pip", "install", "--upgrade", "--python", exe, "pentool"))
    return None


def _echo_manual_hints() -> None:
    click.echo(MANUAL_HINTS, err=True)


def _current_version() -> str:
    try:
        from pentool import __version__
    except ImportError:
        return "unknown"
    return str(__version__)


def run_upgrade(plan: UpgradePlan, timeout: float = 300.0) -> tuple[bool, str]:
    """Run the upgrade command; return (ok, human-readable detail)."""
    try:
        result = subprocess.run(
            list(plan.command),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"could not run {plan.kind} upgrade: {exc}"
    if result.returncode == 0:
        return True, ""
    detail = (result.stderr or result.stdout or "").strip()
    if len(detail) > 800:
        detail = detail[-800:]
    return False, f"{plan.kind} exited with code {result.returncode}" + (f": {detail}" if detail else "")


@click.command("update")
@click.option("--check", is_flag=True, default=False, help="Only check whether a newer version exists; do not install.")
def update(check: bool) -> None:
    """Check GitHub releases and upgrade Pentool to the latest version."""
    current = _current_version()
    click.echo(f"Installed Pentool: {current}")

    info: UpdateInfo = check_update_sync()
    if info.error:
        click.echo(f"Could not check for updates: {info.error}", err=True)
        _echo_manual_hints()
        raise SystemExit(0 if check else 1)

    latest = info.latest_version or current
    if not info.has_update:
        click.echo(f"Pentool {current} is up to date (latest: {latest}).")
        return

    click.echo(f"New version available: {latest} (current: {current})")
    if check:
        click.echo("Run `pentool update` to install it.")
        return

    plan = detect_upgrade_plan()
    if plan is None:
        click.echo(
            "Could not detect how Pentool was installed (no pip/uv/pipx found for this Python).",
            err=True,
        )
        _echo_manual_hints()
        raise SystemExit(1)

    click.echo(f"Updating with {plan.kind}: {' '.join(plan.command)}")
    ok, detail = run_upgrade(plan)
    if not ok:
        click.echo(f"Update failed: {detail}", err=True)
        _echo_manual_hints()
        raise SystemExit(1)
    click.echo(f"Updated Pentool to {latest}. Restart Pentool to use the new version.")
