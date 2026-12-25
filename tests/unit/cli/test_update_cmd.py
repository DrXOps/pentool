"""CLI `pentool update` — check, upgrade detection and graceful failures."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from click.testing import CliRunner

from pentool.cli.main import cli
from pentool.cli.update_cmd import UpgradePlan, detect_upgrade_plan, run_upgrade, update
from pentool.core.updater import UpdateInfo


def _info(has_update: bool, latest: str = "0.7.2", error: str = "") -> UpdateInfo:
    return UpdateInfo(has_update=has_update, latest_version=latest, url="https://example.test/release", error=error)


def test_update_command_is_mounted():
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "update" in result.output


def test_update_help_lists_check():
    result = CliRunner().invoke(update, ["--help"])
    assert result.exit_code == 0
    assert "--check" in result.output


def test_update_check_reports_up_to_date():
    with patch("pentool.cli.update_cmd.check_update_sync", return_value=_info(False, "0.7.1")):
        result = CliRunner().invoke(cli, ["update", "--check"])
    assert result.exit_code == 0
    assert "up to date" in result.output


def test_update_check_does_not_install():
    with (
        patch("pentool.cli.update_cmd.check_update_sync", return_value=_info(True, "0.7.2")),
        patch("pentool.cli.update_cmd.detect_upgrade_plan") as detect,
        patch("pentool.cli.update_cmd.run_upgrade") as upgrade,
    ):
        result = CliRunner().invoke(cli, ["update", "--check"])
    assert result.exit_code == 0
    assert "New version available: 0.7.2" in result.output
    assert "Run `pentool update`" in result.output
    detect.assert_not_called()
    upgrade.assert_not_called()


def test_update_runs_detected_upgrade_and_reports_success():
    plan = UpgradePlan("pip", ("python", "-m", "pip", "install", "--upgrade", "pentool"))
    with (
        patch("pentool.cli.update_cmd.check_update_sync", return_value=_info(True, "0.7.2")),
        patch("pentool.cli.update_cmd.detect_upgrade_plan", return_value=plan),
        patch("pentool.cli.update_cmd.run_upgrade", return_value=(True, "")) as upgrade,
    ):
        result = CliRunner().invoke(cli, ["update"])
    assert result.exit_code == 0
    assert "Updated Pentool to 0.7.2" in result.output
    upgrade.assert_called_once_with(plan)


def test_update_check_network_error_is_graceful():
    with patch("pentool.cli.update_cmd.check_update_sync", return_value=_info(False, "", error="timeout")):
        result = CliRunner().invoke(cli, ["update", "--check"])
    assert result.exit_code == 0
    assert "Could not check for updates: timeout" in result.output
    assert "Traceback" not in result.output


def test_update_network_error_exits_nonzero_without_traceback():
    with patch("pentool.cli.update_cmd.check_update_sync", return_value=_info(False, "", error="HTTP 503")):
        result = CliRunner().invoke(cli, ["update"])
    assert result.exit_code == 1
    assert "Could not check for updates: HTTP 503" in result.output
    assert "Traceback" not in result.output


def test_update_without_detection_prints_manual_hints():
    with (
        patch("pentool.cli.update_cmd.check_update_sync", return_value=_info(True, "0.7.2")),
        patch("pentool.cli.update_cmd.detect_upgrade_plan", return_value=None),
    ):
        result = CliRunner().invoke(cli, ["update"])
    assert result.exit_code == 1
    assert "Could not detect how Pentool was installed" in result.output
    assert "pip install --upgrade pentool" in result.output
    assert "uv tool upgrade pentool" in result.output


def test_update_failure_reports_detail_without_traceback():
    plan = UpgradePlan("pip", ("python", "-m", "pip", "install", "--upgrade", "pentool"))
    with (
        patch("pentool.cli.update_cmd.check_update_sync", return_value=_info(True, "0.7.2")),
        patch("pentool.cli.update_cmd.detect_upgrade_plan", return_value=plan),
        patch("pentool.cli.update_cmd.run_upgrade", return_value=(False, "pip exited with code 1: permission denied")),
    ):
        result = CliRunner().invoke(cli, ["update"])
    assert result.exit_code == 1
    assert "Update failed:" in result.output
    assert "permission denied" in result.output
    assert "Traceback" not in result.output


def test_detect_uv_tool_upgrade(monkeypatch):
    plan = detect_upgrade_plan(
        prefix="/home/u/.local/share/uv/tools/pentool",
        executable="/home/u/.local/share/uv/tools/pentool/bin/python",
        which=lambda name: "/usr/bin/uv" if name == "uv" else None,
    )
    assert plan == UpgradePlan("uv tool", ("/usr/bin/uv", "tool", "upgrade", "pentool"))


def test_detect_pipx_upgrade():
    plan = detect_upgrade_plan(
        prefix="/home/u/.local/pipx/venvs/pentool",
        executable="/home/u/.local/pipx/venvs/pentool/bin/python",
        which=lambda name: "/usr/bin/pipx" if name == "pipx" else None,
    )
    assert plan == UpgradePlan("pipx", ("/usr/bin/pipx", "upgrade", "pentool"))


def test_detect_pip_upgrade(monkeypatch):
    monkeypatch.setattr("pentool.cli.update_cmd._run_probe", lambda command, timeout=20.0: True)
    plan = detect_upgrade_plan(prefix="/tmp/venv", executable="/tmp/venv/bin/python", which=lambda name: None)
    assert plan == UpgradePlan("pip", ("/tmp/venv/bin/python", "-m", "pip", "install", "--upgrade", "pentool"))


def test_detect_uv_pip_fallback_when_venv_has_no_pip(monkeypatch):
    monkeypatch.setattr("pentool.cli.update_cmd._run_probe", lambda command, timeout=20.0: False)
    plan = detect_upgrade_plan(
        prefix="/tmp/venv",
        executable="/tmp/venv/bin/python",
        which=lambda name: "/usr/bin/uv" if name == "uv" else None,
    )
    assert plan == UpgradePlan(
        "uv pip",
        ("/usr/bin/uv", "pip", "install", "--upgrade", "--python", "/tmp/venv/bin/python", "pentool"),
    )


def test_detect_returns_none_without_tools(monkeypatch):
    monkeypatch.setattr("pentool.cli.update_cmd._run_probe", lambda command, timeout=20.0: False)
    assert detect_upgrade_plan(prefix="/tmp/venv", executable="/tmp/venv/bin/python", which=lambda name: None) is None


def test_run_upgrade_success_and_failure(monkeypatch):
    plan = UpgradePlan("pip", ("python", "-m", "pip", "install", "--upgrade", "pentool"))
    monkeypatch.setattr(
        "pentool.cli.update_cmd.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="ok", stderr=""),
    )
    assert run_upgrade(plan) == (True, "")

    monkeypatch.setattr(
        "pentool.cli.update_cmd.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=2, stdout="", stderr="No module named pip"),
    )
    ok, detail = run_upgrade(plan)
    assert ok is False
    assert "No module named pip" in detail

    def _raise(*a, **k):
        raise OSError("uv not found")

    monkeypatch.setattr("pentool.cli.update_cmd.subprocess.run", _raise)
    ok, detail = run_upgrade(plan)
    assert ok is False
    assert "could not run pip upgrade" in detail
