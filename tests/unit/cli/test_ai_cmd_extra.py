"""Unit tests for pentool/cli/ai_cmd.py — the `ai` Click group commands.

The group is not mounted on the root CLI (see cli/main.py comment), so these
tests drive it directly through CliRunner with the factory boundaries mocked:
no install, download, subprocess or TUI is started.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from click.testing import CliRunner

from pentool.cli import ai_cmd
from pentool.services.ai import factory


def _config(**overrides: object) -> SimpleNamespace:
    base: dict[str, object] = {
        "ai_enabled": True,
        "ai_model_path": "",
        "ai_port": 0,
        "ai_host": "127.0.0.1",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _invoke(*args: str, input: str | None = None):  # noqa: A002 - CliRunner keyword
    return CliRunner().invoke(ai_cmd.ai, list(args), input=input)


class TestAiGroup:
    def test_help_lists_all_commands(self) -> None:
        result = CliRunner().invoke(ai_cmd.ai, ["--help"])

        assert result.exit_code == 0
        for name in ("setup", "status", "start", "stop", "remove"):
            assert name in result.output

    def test_ai_group_is_mounted_on_root_cli(self) -> None:
        from pentool.cli.main import cli

        assert "ai" in cli.commands


class TestAiStatus:
    def test_status_shows_disabled_without_model(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        empty = tmp_path / "models"
        empty.mkdir()
        monkeypatch.setattr(factory, "AI_MODELS_DIR", empty)
        monkeypatch.setattr(ai_cmd, "get_config", lambda: _config(ai_enabled=False))

        result = _invoke("status")

        assert result.exit_code == 0
        assert "Отключён" in result.output
        assert "ML-бэкенд:" in result.output
        assert "Модель:     не установлена" in result.output
        assert "Порт:       auto (свободный порт)" in result.output
        assert "pentool ai setup" in result.output
        assert "Путь:" not in result.output
        assert "MCP" not in result.output

    def test_status_shows_enabled_model_path_and_port(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        models = tmp_path / "models"
        models.mkdir()
        (models / "m.gguf").write_bytes(b"x")
        monkeypatch.setattr(factory, "AI_MODELS_DIR", models)
        monkeypatch.setattr(
            ai_cmd,
            "get_config",
            lambda: _config(ai_enabled=True, ai_model_path="/models/m.gguf", ai_port=8080),
        )

        result = _invoke("status")

        assert result.exit_code == 0
        assert "Включён" in result.output
        assert "ML-бэкенд:" in result.output
        assert "Модель:     установлена" in result.output
        assert "Путь:       /models/m.gguf" in result.output
        assert "Порт:       8080" in result.output
        assert "pentool ai setup" not in result.output
        assert "MCP" not in result.output


class TestAiStart:
    def test_start_when_disabled_explains_and_exits_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ai_cmd, "get_config", lambda: _config(ai_enabled=False))
        get_ai = MagicMock()
        monkeypatch.setattr(factory, "get_ai", get_ai)

        result = _invoke("start")

        assert result.exit_code == 0
        assert "отключён" in result.output
        get_ai.assert_not_called()

    def test_start_without_backend_exits_one(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ai_cmd, "get_config", lambda: _config())
        monkeypatch.setattr(factory, "get_ai", lambda cfg: None)

        result = _invoke("start")

        assert result.exit_code == 1
        assert "Не удалось создать AI-бэкенд" in result.output

    def test_start_runs_backend_and_reports_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ai_cmd, "get_config", lambda: _config())
        backend = SimpleNamespace(start=AsyncMock(return_value=True))
        monkeypatch.setattr(factory, "get_ai", lambda cfg: backend)

        result = _invoke("start")

        assert result.exit_code == 0
        assert "ML-бэкенд запущен" in result.output
        backend.start.assert_awaited_once()

    def test_start_reports_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ai_cmd, "get_config", lambda: _config())
        backend = SimpleNamespace(start=AsyncMock(return_value=False))
        monkeypatch.setattr(factory, "get_ai", lambda cfg: backend)

        result = _invoke("start")

        assert result.exit_code == 1
        assert "Не удалось запустить ML-бэкенд" in result.output

    def test_start_without_start_method_prints_message(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ai_cmd, "get_config", lambda: _config())
        monkeypatch.setattr(factory, "get_ai", lambda cfg: SimpleNamespace())

        result = _invoke("start")

        assert result.exit_code == 0
        assert "не поддерживает ручной запуск" in result.output


class TestAiStop:
    def test_stop_reports_lifecycle(self) -> None:
        result = _invoke("stop")

        assert result.exit_code == 0
        assert "остановлен при выходе" in result.output
        assert "ML-бэкенд" in result.output
        assert "MCP" not in result.output


class TestAiSetup:
    def _wire(self, monkeypatch: pytest.MonkeyPatch, *, required: bool, install: object) -> None:
        monkeypatch.setattr(factory, "AI_MODELS_DIR", Path("/tmp/fake-ai-models"))
        monkeypatch.setattr(factory, "ai_setup_required", lambda: required)
        monkeypatch.setattr(factory, "get_model_size_mb", lambda: 7)
        monkeypatch.setattr(factory, "install_ai_components", install)
        monkeypatch.setattr(ai_cmd, "get_config", lambda: _config())

    def test_setup_skips_when_components_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        install = AsyncMock()
        self._wire(monkeypatch, required=False, install=install)

        result = _invoke("setup")

        assert result.exit_code == 0
        assert "уже установлены" in result.output
        install.assert_not_called()

    def test_setup_cancelled_confirmation_does_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        install = AsyncMock()
        self._wire(monkeypatch, required=True, install=install)

        result = _invoke("setup", input="n\n")

        assert result.exit_code == 0
        assert "Установка отменена" in result.output
        install.assert_not_called()

    def test_setup_success_prints_steps_and_next_commands(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def install(cfg: object, progress_cb: object = None) -> bool:
            if progress_cb:
                progress_cb("Downloading model... 50%")
            return True

        self._wire(monkeypatch, required=True, install=install)

        result = _invoke("setup", input="y\n")

        assert result.exit_code == 0
        assert "Установка AI-помощника (модель ~7 MB)" in result.output
        assert "Downloading model... 50%" in result.output
        assert "AI-помощник установлен" in result.output
        assert "pentool ai status" in result.output

    def test_setup_failure_exits_one(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def install(cfg: object, progress_cb: object = None) -> bool:
            return False

        self._wire(monkeypatch, required=True, install=install)

        result = _invoke("setup", input="y\n")

        assert result.exit_code == 1
        assert "Ошибка при установке" in result.output

    def test_setup_force_runs_even_when_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def install(cfg: object, progress_cb: object = None) -> bool:
            return True

        self._wire(monkeypatch, required=False, install=install)

        result = _invoke("setup", "--force", input="y\n")

        assert result.exit_code == 0
        assert "AI-помощник установлен" in result.output

    def test_setup_keyboard_interrupt_exits_one(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._wire(monkeypatch, required=True, install=AsyncMock())

        def _interrupt(coro: object) -> None:
            coro.close()
            raise KeyboardInterrupt

        monkeypatch.setattr(ai_cmd.asyncio, "run", _interrupt)

        result = _invoke("setup", input="y\n")

        assert result.exit_code == 1
        assert "Установка прервана" in result.output


class TestAiRemove:
    def test_remove_deletes_models_and_updates_config(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        models = tmp_path / "models"
        models.mkdir()
        (models / "m.gguf").write_bytes(b"x")
        monkeypatch.setattr(factory, "AI_MODELS_DIR", models)
        cfg = _config(ai_enabled=True, ai_model_path="/models/m.gguf")
        monkeypatch.setattr(ai_cmd, "get_config", lambda: cfg)

        result = _invoke("remove", "--yes")

        assert result.exit_code == 0
        assert not models.exists()
        assert cfg.ai_enabled is False
        assert cfg.ai_model_path == ""
        assert "AI-компоненты удалены" in result.output
        assert result.output.count("Удалено") == 1
        assert "MCP" not in result.output

    def test_remove_without_dirs_still_succeeds(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "AI_MODELS_DIR", tmp_path / "absent-models")
        cfg = _config()
        monkeypatch.setattr(ai_cmd, "get_config", lambda: cfg)

        result = _invoke("remove", "--yes")

        assert result.exit_code == 0
        assert "AI-компоненты удалены" in result.output
        assert "Удалено" not in result.output
        assert cfg.ai_enabled is False
