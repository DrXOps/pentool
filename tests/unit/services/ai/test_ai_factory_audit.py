"""Unit tests: services/ai/factory.py, audit_log.py and gateway.py.

External boundaries are mocked: ``shutil.which`` / ``subprocess.run`` /
``urllib.request.urlopen`` and the factory's module globals are replaced with
fakes (no subprocess, no network, no real download), and the audit log writes
into a ``tmp_path`` LOGS_DIR.
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pentool.services.ai import audit_log, factory, gateway


def _config(**overrides: object) -> SimpleNamespace:
    base: dict[str, object] = {
        "ai_enabled": True,
        "ai_mcp_port": 0,
        "ai_mcp_model_path": "/models/model.gguf",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class TestGetAi:
    def test_disabled_returns_none(self) -> None:
        assert factory.get_ai(_config(ai_enabled=False)) is None

    def test_force_starts_even_when_disabled(self) -> None:
        backend = factory.get_ai(_config(ai_enabled=False, ai_mcp_port=8080), _force=True)
        assert isinstance(backend, factory.MCPBackend)
        assert backend._mcp_cmd is None

    def test_stdio_mode_builds_command_from_explicit_model(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_build_mcp_cmd", lambda path: ["built", path])
        backend = factory.get_ai(_config(ai_mcp_model_path="/models/m.gguf"))
        assert isinstance(backend, factory.MCPBackend)
        assert backend._mcp_cmd == ["built", "/models/m.gguf"]

    def test_stdio_mode_falls_back_to_default_model(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_find_default_model", lambda: "/default/m.gguf")
        monkeypatch.setattr(factory, "_build_mcp_cmd", lambda path: ["built", path])
        backend = factory.get_ai(_config(ai_mcp_model_path=""))
        assert backend._mcp_cmd == ["built", "/default/m.gguf"]

    def test_no_model_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_find_default_model", lambda: None)
        assert factory.get_ai(_config(ai_mcp_model_path="")) is None


class TestFindDefaultModel:
    def test_missing_dir_returns_none(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "AI_MODELS_DIR", tmp_path / "absent")
        assert factory._find_default_model() is None

    def test_dir_without_models_returns_none(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        models = tmp_path / "models"
        models.mkdir()
        (models / "notes.txt").write_text("no model here", encoding="utf-8")
        monkeypatch.setattr(factory, "AI_MODELS_DIR", models)
        assert factory._find_default_model() is None

    def test_returns_bin_model_when_present(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        models = tmp_path / "models"
        models.mkdir()
        (models / "notes.txt").write_text("no model here", encoding="utf-8")
        bin_file = models / "weights.bin"
        bin_file.write_bytes(b"0")
        monkeypatch.setattr(factory, "AI_MODELS_DIR", models)
        assert factory._find_default_model() == str(bin_file)


class TestBuildMcpCmd:
    def test_prefers_installed_entry_point(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            factory.shutil,
            "which",
            lambda name: "/usr/bin/pentool-mcp-server" if name == "pentool-mcp-server" else None,
        )
        assert factory._build_mcp_cmd("/m.gguf") == ["/usr/bin/pentool-mcp-server", "--model", "/m.gguf"]

    def test_falls_back_to_local_server_script(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory.shutil, "which", lambda name: None)
        server_dir = tmp_path / "mcp_server"
        server_dir.mkdir()
        (server_dir / "server.py").write_text("# stub", encoding="utf-8")
        monkeypatch.setattr(factory, "AI_MCP_DIR", server_dir)
        assert factory._build_mcp_cmd("/m.gguf") == ["python", str(server_dir / "server.py"), "--model", "/m.gguf"]

    def test_echo_stub_when_nothing_installed(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory.shutil, "which", lambda name: None)
        monkeypatch.setattr(factory, "AI_MCP_DIR", tmp_path / "missing")
        cmd = factory._build_mcp_cmd("/m.gguf")
        assert cmd[:1] == ["echo"]
        assert "не установлен" in cmd[1]


class TestRunningHelpers:
    def test_is_ai_running_false_without_backend(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        assert factory.is_ai_running() is False

    def test_is_ai_running_true_when_mcp_process_alive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.services.ai import provider

        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", MagicMock())
        monkeypatch.setattr(provider, "is_mcp_running", lambda: True)
        assert factory.is_ai_running() is True

    def test_is_ai_running_false_when_probe_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.services.ai import provider

        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", MagicMock())
        monkeypatch.setattr(provider, "is_mcp_running", MagicMock(side_effect=RuntimeError("probe failed")))
        assert factory.is_ai_running() is False

    def test_get_active_backend_returns_module_value(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MagicMock()
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", backend)
        assert factory.get_active_backend() is backend


class TestStartAi:
    @pytest.mark.asyncio
    async def test_returns_true_when_backend_already_active(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", MagicMock())
        monkeypatch.setattr(factory, "get_ai", MagicMock(side_effect=AssertionError("must not be called")))
        assert await factory.start_ai(_config()) is True

    @pytest.mark.asyncio
    async def test_disabled_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        assert await factory.start_ai(_config(ai_enabled=False)) is False
        assert factory._ACTIVE_BACKEND is None

    @pytest.mark.asyncio
    async def test_no_backend_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        monkeypatch.setattr(factory, "get_ai", lambda cfg, _force=False: None)
        assert await factory.start_ai(_config()) is False
        assert factory._ACTIVE_BACKEND is None

    @pytest.mark.asyncio
    async def test_start_exception_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        fake = SimpleNamespace(start=AsyncMock(side_effect=OSError("spawn denied")))
        monkeypatch.setattr(factory, "get_ai", lambda cfg, _force=False: fake)
        assert await factory.start_ai(_config()) is False
        assert factory._ACTIVE_BACKEND is None

    @pytest.mark.asyncio
    async def test_successful_start_sets_active_backend(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        fake = SimpleNamespace(start=AsyncMock(return_value=True))
        monkeypatch.setattr(factory, "get_ai", lambda cfg, _force=False: fake)
        assert await factory.start_ai(_config()) is True
        assert factory._ACTIVE_BACKEND is fake
        fake.start.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_failed_start_keeps_backend_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        fake = SimpleNamespace(start=AsyncMock(return_value=False))
        monkeypatch.setattr(factory, "get_ai", lambda cfg, _force=False: fake)
        assert await factory.start_ai(_config()) is False
        assert factory._ACTIVE_BACKEND is None

    @pytest.mark.asyncio
    async def test_force_starts_with_disabled_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        fake = SimpleNamespace(start=AsyncMock(return_value=True))
        monkeypatch.setattr(factory, "get_ai", lambda cfg, _force=False: fake)
        assert await factory.start_ai(_config(ai_enabled=False), _force=True) is True
        assert factory._ACTIVE_BACKEND is fake


class TestStopAi:
    @pytest.mark.asyncio
    async def test_stop_ai_closes_backend_and_audit_log(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = SimpleNamespace(close=AsyncMock())
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", fake)
        audit_close = MagicMock()
        monkeypatch.setattr(audit_log, "close", audit_close)
        await factory.stop_ai()
        assert factory._ACTIVE_BACKEND is None
        fake.close.assert_awaited_once()
        audit_close.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_stop_ai_swallows_close_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("close failed")))
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", fake)
        monkeypatch.setattr(audit_log, "close", MagicMock(side_effect=RuntimeError("audit close failed")))
        await factory.stop_ai()
        assert factory._ACTIVE_BACKEND is None

    @pytest.mark.asyncio
    async def test_stop_ai_without_backend_still_closes_audit_log(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        audit_close = MagicMock()
        monkeypatch.setattr(audit_log, "close", audit_close)
        await factory.stop_ai()
        audit_close.assert_called_once_with()


class TestEnsureBackend:
    @pytest.mark.asyncio
    async def test_returns_active_backend_when_process_alive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.services.ai import provider

        backend = MagicMock()
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", backend)
        monkeypatch.setattr(provider, "is_mcp_running", lambda: True)
        assert await factory.ensure_backend(_config()) is backend

    @pytest.mark.asyncio
    async def test_restarts_when_process_died(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.services.ai import provider

        dead = MagicMock()
        restarted = MagicMock()
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", dead)
        monkeypatch.setattr(provider, "is_mcp_running", lambda: False)

        async def fake_start(config: object, _force: bool = False) -> bool:
            factory._ACTIVE_BACKEND = restarted
            return True

        monkeypatch.setattr(factory, "start_ai", fake_start)
        assert await factory.ensure_backend(_config()) is restarted

    @pytest.mark.asyncio
    async def test_returns_none_when_start_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        monkeypatch.setattr(factory, "start_ai", AsyncMock(return_value=False))
        assert await factory.ensure_backend(_config()) is None

    @pytest.mark.asyncio
    async def test_uses_global_config_when_none_given(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.core import config as config_mod

        cfg = _config()
        monkeypatch.setattr(factory, "_ACTIVE_BACKEND", None)
        monkeypatch.setattr(config_mod, "get_config", lambda: cfg)
        captured: dict[str, object] = {}

        async def fake_start(config: object = None, _force: bool = False) -> bool:
            captured["cfg"] = config
            captured["force"] = _force
            factory._ACTIVE_BACKEND = MagicMock()
            return True

        monkeypatch.setattr(factory, "start_ai", fake_start)
        result = await factory.ensure_backend(None, _force=True)
        assert result is factory._ACTIVE_BACKEND
        assert captured["cfg"] is cfg
        assert captured["force"] is True


class TestAiSetupHelpers:
    def test_setup_required_when_dir_missing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "AI_MODELS_DIR", tmp_path / "missing")
        assert factory.ai_setup_required() is True

    def test_setup_required_when_dir_empty(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        monkeypatch.setattr(factory, "AI_MODELS_DIR", empty)
        assert factory.ai_setup_required() is True

    def test_setup_not_required_when_model_present(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        models = tmp_path / "models"
        models.mkdir()
        (models / "m.gguf").write_bytes(b"0")
        monkeypatch.setattr(factory, "AI_MODELS_DIR", models)
        assert factory.ai_setup_required() is False

    def test_model_size_and_requirements(self) -> None:
        assert factory.get_model_size_mb() == 363
        req = factory.get_ai_system_requirements()
        assert req["parameters"] == "350M"
        assert req["context_len"] == "131072"
        assert req["accelerator"] == "CPU only (no GPU required)"


class TestInstallAiComponents:
    @pytest.mark.asyncio
    async def test_existing_model_and_installed_server_updates_config(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models = tmp_path / "models"
        mcp = tmp_path / "mcp"
        monkeypatch.setattr(factory, "AI_MODELS_DIR", models)
        monkeypatch.setattr(factory, "AI_MCP_DIR", mcp)
        monkeypatch.setattr(factory, "_is_mcp_server_installed", lambda: True)
        model_path = models / "lfm-2.5-350m-heretic.gguf"
        progress: list[str] = []
        cfg = _config(ai_enabled=False, ai_mcp_model_path="")

        # install_ai_components creates the model dir first; pre-create the model after mkdir via wrapper
        async def fake_download(dest: Path, progress_cb: object = None) -> bool:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"stub")
            return True

        monkeypatch.setattr(factory, "_download_gguf", fake_download)
        ok = await factory.install_ai_components(cfg, progress_cb=progress.append)

        assert ok is True
        assert model_path.exists()
        assert cfg.ai_enabled is True
        assert cfg.ai_mcp_model_path == str(model_path)
        assert progress == ["MCP-сервер уже установлен"]

    @pytest.mark.asyncio
    async def test_missing_server_falls_back_to_stub(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        models = tmp_path / "models"
        models.mkdir()
        (models / "lfm-2.5-350m-heretic.gguf").write_bytes(b"stub")
        mcp = tmp_path / "mcp"
        monkeypatch.setattr(factory, "AI_MODELS_DIR", models)
        monkeypatch.setattr(factory, "AI_MCP_DIR", mcp)
        monkeypatch.setattr(factory, "_is_mcp_server_installed", lambda: False)
        pip = MagicMock(return_value=False)
        monkeypatch.setattr(factory, "_try_pip_install_mcp_server", pip)
        progress: list[str] = []
        cfg = _config(ai_enabled=False, ai_mcp_model_path="")

        ok = await factory.install_ai_components(cfg, progress_cb=progress.append)

        assert ok is True
        pip.assert_called_once_with()
        server_py = mcp / "server.py"
        assert server_py.exists()
        assert b"def handle_request" in server_py.read_bytes()
        assert any("Установка MCP-сервера" in msg for msg in progress)
        assert cfg.ai_mcp_model_path == str(models / "lfm-2.5-350m-heretic.gguf")

    def test_stub_is_not_overwritten_when_present(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        mcp = tmp_path / "mcp"
        mcp.mkdir()
        server_py = mcp / "server.py"
        server_py.write_text("# hand-written server", encoding="utf-8")
        monkeypatch.setattr(factory, "AI_MCP_DIR", mcp)

        factory._ensure_mcp_server_stub()

        assert server_py.read_text(encoding="utf-8") == "# hand-written server"

    @pytest.mark.asyncio
    async def test_pip_install_success_skips_stub(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        models = tmp_path / "models"
        models.mkdir()
        (models / "lfm-2.5-350m-heretic.gguf").write_bytes(b"stub")
        mcp = tmp_path / "mcp"
        monkeypatch.setattr(factory, "AI_MODELS_DIR", models)
        monkeypatch.setattr(factory, "AI_MCP_DIR", mcp)
        monkeypatch.setattr(factory, "_is_mcp_server_installed", lambda: False)
        monkeypatch.setattr(factory, "_try_pip_install_mcp_server", lambda: True)
        cfg = _config(ai_enabled=False, ai_mcp_model_path="")

        assert await factory.install_ai_components(cfg) is True
        assert not (mcp / "server.py").exists()
        assert cfg.ai_enabled is True

    @pytest.mark.asyncio
    async def test_download_failure_returns_false(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "AI_MODELS_DIR", tmp_path / "models")
        monkeypatch.setattr(factory, "AI_MCP_DIR", tmp_path / "mcp")
        monkeypatch.setattr(factory, "_download_gguf", AsyncMock(return_value=False))
        cfg = _config(ai_enabled=False, ai_mcp_model_path="")

        assert await factory.install_ai_components(cfg) is False
        assert cfg.ai_enabled is False
        assert cfg.ai_mcp_model_path == ""


class TestMcpServerProbes:
    def test_is_mcp_server_installed_true_when_entry_point_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory.shutil, "which", lambda name: "/usr/bin/pentool-mcp-server")
        assert factory._is_mcp_server_installed() is True

    def test_is_mcp_server_installed_false_when_absent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory.shutil, "which", lambda name: None)
        assert factory._is_mcp_server_installed() is False

    def test_pip_install_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
        run = MagicMock(return_value=SimpleNamespace(returncode=0))
        monkeypatch.setattr(subprocess, "run", run)

        assert factory._try_pip_install_mcp_server() is True

        args = run.call_args.args[0]
        assert args[:4] == [sys.executable, "-m", "pip", "install"]
        assert "pentool-mcp-server>=0.1.0" in args
        assert run.call_args.kwargs["timeout"] == 120
        assert run.call_args.kwargs["check"] is False

    def test_pip_install_nonzero_exit_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(subprocess, "run", MagicMock(return_value=SimpleNamespace(returncode=1)))
        assert factory._try_pip_install_mcp_server() is False

    def test_pip_install_exception_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=OSError("pip missing")))
        assert factory._try_pip_install_mcp_server() is False


class TestDownloadGguf:
    def test_download_url_points_to_huggingface(self) -> None:
        url = factory._get_model_download_url()
        assert url.startswith("https://huggingface.co/")
        assert url.endswith(".gguf")

    @pytest.mark.asyncio
    async def test_download_error_returns_false_and_cleans_tmp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(urllib.request, "urlopen", MagicMock(side_effect=OSError("offline")))
        dest = tmp_path / "model.gguf"

        assert await factory._download_gguf(dest) is False
        assert not dest.exists()
        assert not (tmp_path / "model.gguf.part").exists()

    @pytest.mark.asyncio
    async def test_download_too_small_returns_false_with_progress(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _Resp:
            headers = {"Content-Length": "10"}

            def __init__(self) -> None:
                self._chunks = [b"12345", b"67890", b""]

            def read(self, _n: int) -> bytes:
                return self._chunks.pop(0)

            def __enter__(self) -> "_Resp":
                return self

            def __exit__(self, *exc_info: object) -> bool:
                return False

        monkeypatch.setattr(urllib.request, "urlopen", MagicMock(return_value=_Resp()))
        progress: list[str] = []
        dest = tmp_path / "model.gguf"

        assert await factory._download_gguf(dest, progress_cb=progress.append) is False
        assert not dest.exists()
        assert not (tmp_path / "model.gguf.part").exists()
        assert any("50%" in msg for msg in progress)
        assert any("100%" in msg for msg in progress)

    @pytest.mark.asyncio
    async def test_download_success_replaces_destination(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        class _FakeTmp:
            def __init__(self, real: Path) -> None:
                self._real = real

            def __fspath__(self) -> str:
                return str(self._real)

            def exists(self) -> bool:
                return self._real.exists()

            def stat(self) -> SimpleNamespace:
                return SimpleNamespace(st_size=150_000_000)

            def unlink(self, missing_ok: bool = False) -> None:
                self._real.unlink(missing_ok=missing_ok)

            def replace(self, dest: "_FakeDest") -> None:
                dest.source = self

        class _FakeDest:
            def __init__(self) -> None:
                self.source: object = None

            def with_suffix(self, suffix: str) -> _FakeTmp:
                return _FakeTmp(tmp_path / f"model_dl{suffix}")

        class _Resp:
            headers = {"Content-Length": "5"}

            def __init__(self) -> None:
                self._chunks = [b"12345", b""]

            def read(self, _n: int) -> bytes:
                return self._chunks.pop(0)

            def __enter__(self) -> "_Resp":
                return self

            def __exit__(self, *exc_info: object) -> bool:
                return False

        monkeypatch.setattr(urllib.request, "urlopen", MagicMock(return_value=_Resp()))
        dest = _FakeDest()

        assert await factory._download_gguf(dest) is True  # type: ignore[arg-type]
        assert isinstance(dest.source, _FakeTmp)
        assert (tmp_path / "model_dl.gguf.part").exists()


class TestGateway:
    def test_state_reports_disabled_when_ai_is_off(self) -> None:
        state = gateway.Gateway(_config(ai_enabled=False)).state()

        assert state["backend"] == "none"
        assert state["reason"] == "ai_enabled is off"

    @pytest.mark.asyncio
    async def test_classify_returns_none(self) -> None:
        assert await gateway.Gateway(_config()).classify("GET / HTTP/1.1", "HTTP/1.1 200 OK") is None

    def test_state_config_error_reads_as_no_ai(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import pentool.core.config as config_mod

        monkeypatch.setattr(config_mod, "get_config", MagicMock(side_effect=RuntimeError("broken config")))

        state = gateway.Gateway().state()

        assert state["backend"] == "none"
        assert "config unavailable: RuntimeError" in state["reason"]

    def test_state_probe_error_reads_as_not_running(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.services.ai import provider

        monkeypatch.setattr(provider, "is_mcp_running", MagicMock(side_effect=RuntimeError("probe failed")))

        state = gateway.Gateway(_config()).state()

        assert state["backend"] == "none"
        assert "not running" in state["reason"]
        assert state["model"] == "/models/model.gguf"

    def test_state_reports_live_model_backend(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.services.ai import provider

        monkeypatch.setattr(provider, "is_mcp_running", lambda: True)

        state = gateway.Gateway(_config()).state()

        assert state["backend"] == "model-mcp"
        assert state["model"] == "/models/model.gguf"
        assert state["reason"] == "MCP subprocess is alive"

    @pytest.mark.asyncio
    async def test_generate_returns_none_when_backend_factory_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "ensure_backend", AsyncMock(side_effect=RuntimeError("no backend")))
        assert await gateway.Gateway(_config()).generate("choose_checks") is None

    @pytest.mark.asyncio
    async def test_generate_returns_none_without_backend(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "ensure_backend", AsyncMock(return_value=None))
        assert await gateway.Gateway(_config()).generate("choose_checks") is None

    @pytest.mark.asyncio
    async def test_generate_delegates_to_backend(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = SimpleNamespace(generate=AsyncMock(return_value={"items": ["x"]}))
        monkeypatch.setattr(factory, "ensure_backend", AsyncMock(return_value=backend))

        result = await gateway.Gateway(_config()).generate("choose_checks", {"url": "u"})

        assert result == {"items": ["x"]}
        backend.generate.assert_awaited_once_with("choose_checks", {"url": "u"})

    @pytest.mark.asyncio
    async def test_generate_swallows_backend_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = SimpleNamespace(generate=AsyncMock(side_effect=RuntimeError("model crashed")))
        monkeypatch.setattr(factory, "ensure_backend", AsyncMock(return_value=backend))
        assert await gateway.Gateway(_config()).generate("choose_checks") is None

    def test_get_gateway_is_singleton_until_reset(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(gateway, "_GATEWAY", None)

        first = gateway.get_gateway(_config())
        second = gateway.get_gateway()
        assert first is second

        gateway.reset_gateway()
        assert gateway._GATEWAY is None
        assert gateway.get_gateway(_config()) is not first


class TestAuditLog:
    @pytest.fixture
    def audit_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        import pentool.core.config as config_mod

        monkeypatch.setattr(config_mod, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(audit_log, "_AUDIT_FD", None)
        monkeypatch.setattr(audit_log, "_AUDIT_FILE", None)
        yield tmp_path
        audit_log.close()
        monkeypatch.setattr(audit_log, "_AUDIT_FD", None)
        monkeypatch.setattr(audit_log, "_AUDIT_FILE", None)

    def test_trunc_helper(self) -> None:
        assert audit_log._trunc(None, 10) == ""
        assert audit_log._trunc("", 10) == ""
        assert audit_log._trunc("short", 10) == "short"
        assert audit_log._trunc("0123456789abcdef", 10) == "0123456789..."

    def test_audit_path_uses_logs_dir(self, audit_dir: Path) -> None:
        assert audit_log._get_audit_path() == audit_dir / "ai_audit.jsonl"

    def test_log_writes_truncated_request_and_response(self, audit_dir: Path) -> None:
        prompt_data = {
            "system_prompt": "p" * 250,
            "context": {"blob": "c" * 600},
            "max_tokens": 512,
            "temperature": 0.7,
        }

        audit_log.log(
            task="choose_checks",
            prompt_data=prompt_data,
            raw_response="raw-output",
            parsed_response={"items": ["a"]},
        )

        lines = (audit_dir / "ai_audit.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert record["task"] == "choose_checks"
        assert record["ts"]
        request = record["request"]
        assert request["system_prompt_preview"] == "p" * 200 + "..."
        assert request["context_full_truncated"] is True
        assert len(request["context_preview"]) == 503
        assert request["max_tokens"] == 512
        assert request["temperature"] == 0.7
        response = record["response"]
        assert response["raw"] == "raw-output"
        assert response["error"] is None
        assert response["parsed"] == {"items": ["a"]}

    def test_log_omits_parsed_on_error_and_accepts_no_prompt(self, audit_dir: Path) -> None:
        audit_log.log(task="xss_waf_bypass", error="timeout", parsed_response={"ignored": True})

        record = json.loads((audit_dir / "ai_audit.jsonl").read_text(encoding="utf-8").splitlines()[0])

        assert record["request"] == {}
        assert record["response"] == {"raw": "", "error": "timeout"}
        assert "parsed" not in record["response"]

    def test_log_short_context_is_not_truncated(self, audit_dir: Path) -> None:
        audit_log.log(task="choose_checks", prompt_data={"context": {"k": "v"}, "system_prompt": "short"})

        record = json.loads((audit_dir / "ai_audit.jsonl").read_text(encoding="utf-8").splitlines()[0])

        assert record["request"]["context_full_truncated"] is False
        assert record["request"]["system_prompt_preview"] == "short"
        assert record["request"]["context_preview"] == '{"k": "v"}'

    def test_log_returns_quietly_when_open_fails(self, audit_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(audit_log, "_ensure_fd", MagicMock(side_effect=OSError("cannot open")))

        audit_log.log(task="choose_checks", error="x")

        assert not (audit_dir / "ai_audit.jsonl").exists()

    def test_log_swallows_write_errors(self, audit_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        class _FailingFile:
            def write(self, text: str) -> int:
                raise OSError("disk full")

            def flush(self) -> None:
                raise OSError("disk full")

        monkeypatch.setattr(audit_log, "_AUDIT_FD", _FailingFile())

        audit_log.log(task="choose_checks", error="x")

        assert audit_log._AUDIT_FD is not None

    def test_close_when_not_open_is_noop(self, audit_dir: Path) -> None:
        audit_log.close()
        assert audit_log._AUDIT_FD is None

    def test_close_swallows_fd_errors(self, audit_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        broken = MagicMock()
        broken.close.side_effect = OSError("already closed")
        monkeypatch.setattr(audit_log, "_AUDIT_FD", broken)

        audit_log.close()

        assert audit_log._AUDIT_FD is None
        assert audit_log._AUDIT_FILE is None

    def test_log_writes_multiple_records_append(self, audit_dir: Path) -> None:
        audit_log.log(task="first", raw_response="one")
        audit_log.log(task="second", raw_response="two")

        lines = (audit_dir / "ai_audit.jsonl").read_text(encoding="utf-8").splitlines()

        assert [json.loads(line)["task"] for line in lines] == ["first", "second"]
        assert audit_log._AUDIT_FILE == audit_dir / "ai_audit.jsonl"
