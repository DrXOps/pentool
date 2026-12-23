"""Unit tests: services/ai/provider.py — MCPBackend without spawning a subprocess.

The subprocess boundary (``asyncio.create_subprocess_exec``) is mocked and the
stdio pipes are in-memory doubles, so these tests run on every platform and
cover start/restart, JSON-RPC request/response handling, task dispatch,
health checks, close and the process-status helpers.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from pentool.services.ai import audit_log, provider
from pentool.services.ai.provider import MCPBackend


class _FakeStdin:
    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.drain_calls = 0

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        self.drain_calls += 1


class _FakeStdout:
    def __init__(self, lines: list[bytes] | None = None, error: Exception | None = None) -> None:
        self._lines = list(lines or [])
        self._error = error

    async def readline(self) -> bytes:
        if self._lines:
            return self._lines.pop(0)
        if self._error is not None:
            raise self._error
        return b""


class _BlockingStdout:
    """readline() that never returns (for cancellation tests)."""

    def __init__(self, gate: asyncio.Event) -> None:
        self._gate = gate

    async def readline(self) -> bytes:
        await self._gate.wait()
        return b""


class _FakeProcess:
    def __init__(
        self,
        pid: int = 4242,
        *,
        wait_error: Exception | None = None,
        stderr: object | None = None,
        returncode: int | None = None,
    ) -> None:
        self.pid = pid
        self.returncode = returncode
        self.stdin = _FakeStdin()
        self.stdout = _FakeStdout()
        self.stderr = stderr if stderr is not None else _FakeStdout()
        self.terminated = False
        self.killed = False
        self.wait_calls = 0
        self._wait_error = wait_error

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        self.wait_calls += 1
        if self._wait_error is not None:
            raise self._wait_error
        self.returncode = 0
        return 0


def _backend_with_process(process: _FakeProcess | None = None) -> MCPBackend:
    backend = MCPBackend(mcp_cmd=["fake"])
    proc = process if process is not None else _FakeProcess()
    backend._process = proc
    backend._stdin = proc.stdin
    backend._stdout = proc.stdout
    return backend


def _result_line(result: dict) -> list[bytes]:
    return [(json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}) + "\n").encode("utf-8")]


class TestProcessHelpers:
    def test_is_mcp_busy_reflects_pending_counter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PENDING_REQUESTS", 0)
        assert provider.is_mcp_busy() is False
        monkeypatch.setattr(provider, "_MCP_PENDING_REQUESTS", 2)
        assert provider.is_mcp_busy() is True

    def test_is_mcp_running_false_without_pid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PROCESS_PID", None)
        assert provider.is_mcp_running() is False

    def test_is_mcp_running_true_when_process_check_succeeds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PROCESS_PID", 4242)
        kill = MagicMock()
        monkeypatch.setattr(provider.os, "kill", kill)
        assert provider.is_mcp_running() is True
        kill.assert_called_once_with(4242, 0)

    def test_is_mcp_running_clears_stale_pid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PROCESS_PID", 4242)
        monkeypatch.setattr(provider.os, "kill", MagicMock(side_effect=OSError("no such process")))
        assert provider.is_mcp_running() is False
        assert provider._MCP_PROCESS_PID is None


class TestStart:
    @pytest.mark.asyncio
    async def test_start_without_command_returns_false(self) -> None:
        backend = MCPBackend()
        assert await backend.start() is False
        assert backend._process is None

    @pytest.mark.asyncio
    async def test_start_creates_process_and_sets_global_pid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PROCESS_PID", None)
        process = _FakeProcess(pid=4242)
        create = AsyncMock(return_value=process)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
        backend = MCPBackend(mcp_cmd=["fake-server", "--model", "m.gguf"])

        assert await backend.start() is True

        create.assert_awaited_once_with(
            "fake-server",
            "--model",
            "m.gguf",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert backend._process is process
        assert backend._stdin is process.stdin
        assert backend._stdout is process.stdout
        assert provider._MCP_PROCESS_PID == 4242
        assert backend._stderr_task is not None
        await backend.close()

    @pytest.mark.asyncio
    async def test_start_failure_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("spawn denied")))
        backend = MCPBackend(mcp_cmd=["fake-server"])
        assert await backend.start() is False
        assert backend._process is None


class TestDrainStderr:
    @pytest.mark.asyncio
    async def test_drain_stderr_reads_until_eof(self) -> None:
        stream = asyncio.StreamReader()
        stream.feed_data(b"first warning\nsecond warning\n")
        stream.feed_eof()
        process = _FakeProcess(stderr=stream)
        backend = MCPBackend()
        backend._process = process
        await backend._drain_stderr()
        assert process.stderr.at_eof()

    @pytest.mark.asyncio
    async def test_drain_stderr_swallows_read_errors(self) -> None:
        class _RaisingStderr:
            def __init__(self) -> None:
                self.calls = 0

            async def readline(self) -> bytes:
                self.calls += 1
                raise ValueError("pipe broken")

        stderr = _RaisingStderr()
        process = _FakeProcess()
        process.stderr = stderr
        backend = MCPBackend()
        backend._process = process
        await backend._drain_stderr()
        assert stderr.calls == 1

    @pytest.mark.asyncio
    async def test_drain_stderr_propagates_cancellation(self) -> None:
        gate = asyncio.Event()
        process = _FakeProcess(stderr=_BlockingStdout(gate))
        backend = MCPBackend()
        backend._process = process
        task = asyncio.create_task(backend._drain_stderr())
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


class TestEnsureAlive:
    @pytest.mark.asyncio
    async def test_alive_process_needs_no_restart(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = _backend_with_process(_FakeProcess(returncode=None))
        start = AsyncMock(return_value=True)
        monkeypatch.setattr(backend, "start", start)
        assert await backend._ensure_alive() is True
        start.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dead_process_is_restarted_and_counter_reset(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = _backend_with_process(_FakeProcess(returncode=2))
        backend._restart_count = 1
        start = AsyncMock(return_value=True)
        monkeypatch.setattr(backend, "start", start)
        assert await backend._ensure_alive() is True
        start.assert_awaited_once()
        assert backend._restart_count == 0
        assert backend._process is None
        assert backend._stdin is None
        assert backend._stdout is None

    @pytest.mark.asyncio
    async def test_restart_limit_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        backend._restart_count = backend._max_restarts
        start = AsyncMock(return_value=True)
        monkeypatch.setattr(backend, "start", start)
        assert await backend._ensure_alive() is False
        start.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_failed_restart_returns_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = _backend_with_process(_FakeProcess(returncode=1))
        backend._restart_count = 0
        monkeypatch.setattr(backend, "start", AsyncMock(return_value=False))
        assert await backend._ensure_alive() is False
        assert backend._restart_count == 1


class TestCallTool:
    @pytest.mark.asyncio
    async def test_server_not_alive_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        monkeypatch.setattr(backend, "_ensure_alive", AsyncMock(return_value=False))
        assert await backend._call_tool("generate_payload", {"n": 1}) is None
        assert backend._req_id == 0

    @pytest.mark.asyncio
    async def test_call_tool_writes_jsonrpc_request_and_parses_result(self) -> None:
        result = {"content": [{"type": "text", "text": "{}"}]}
        process = _FakeProcess(returncode=None)
        process.stdout = _FakeStdout(_result_line(result))
        backend = _backend_with_process(process)

        response = await backend._call_tool("generate_payload", {"n": 1})

        assert response == result
        assert backend._req_id == 1
        assert backend._io_lock is not None
        assert process.stdin.drain_calls == 1
        sent = json.loads(process.stdin.written[0].decode("utf-8").strip())
        assert sent == {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "generate_payload", "arguments": {"n": 1}},
        }

    @pytest.mark.asyncio
    async def test_error_response_returns_none(self) -> None:
        line = (json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "nope"}}) + "\n").encode()
        process = _FakeProcess(returncode=None)
        process.stdout = _FakeStdout([line])
        backend = _backend_with_process(process)
        assert await backend._call_tool("health", {}) is None

    @pytest.mark.asyncio
    async def test_empty_line_returns_none(self) -> None:
        process = _FakeProcess(returncode=None)
        process.stdout = _FakeStdout([b""])
        backend = _backend_with_process(process)
        assert await backend._call_tool("health", {}) is None

    @pytest.mark.asyncio
    async def test_timeout_returns_none(self) -> None:
        process = _FakeProcess(returncode=None)
        process.stdout = _FakeStdout(error=asyncio.TimeoutError())
        backend = _backend_with_process(process)
        assert await backend._call_tool("health", {}) is None

    @pytest.mark.asyncio
    async def test_stream_error_returns_none(self) -> None:
        process = _FakeProcess(returncode=None)
        process.stdout = _FakeStdout(error=OSError("pipe closed"))
        backend = _backend_with_process(process)
        assert await backend._call_tool("health", {}) is None

    @pytest.mark.asyncio
    async def test_invalid_json_line_returns_none(self) -> None:
        process = _FakeProcess(returncode=None)
        process.stdout = _FakeStdout([b"not-json\n"])
        backend = _backend_with_process(process)
        assert await backend._call_tool("health", {}) is None


class TestGenerate:
    @pytest.mark.asyncio
    async def test_unknown_task_returns_none_without_calling_server(self, monkeypatch: pytest.MonkeyPatch) -> None:
        audit = MagicMock()
        monkeypatch.setattr(audit_log, "log", audit)
        backend = MCPBackend()
        call = AsyncMock()
        monkeypatch.setattr(backend, "_call_tool", call)
        assert await backend.generate("definitely_not_a_registered_task") is None
        call.assert_not_awaited()
        audit.assert_not_called()

    @pytest.mark.asyncio
    async def test_generate_parses_text_content_and_tracks_pending(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PENDING_REQUESTS", 0)
        audit = MagicMock()
        monkeypatch.setattr(audit_log, "log", audit)
        backend = MCPBackend()
        seen: dict[str, object] = {}

        async def fake_call(tool_name: str, arguments: dict) -> dict:
            seen["tool"] = tool_name
            seen["args"] = arguments
            seen["pending"] = provider._MCP_PENDING_REQUESTS
            return {"content": [{"type": "text", "text": '{"items": ["a", "b"]}'}]}

        monkeypatch.setattr(backend, "_call_tool", fake_call)
        result = await backend.generate("choose_checks", {"url": "http://example.com"})

        assert result == {"items": ["a", "b"]}
        assert seen["tool"] == "generate_payload"
        assert seen["args"]["task"] == "choose_checks"
        assert seen["args"]["context"] == {"url": "http://example.com"}
        assert "system_prompt" in seen["args"]
        assert seen["pending"] == 1
        assert provider._MCP_PENDING_REQUESTS == 0
        audit.assert_called_once()
        kwargs = audit.call_args.kwargs
        assert kwargs["task"] == "choose_checks"
        assert kwargs["raw_response"] == '{"items": ["a", "b"]}'
        assert kwargs["parsed_response"] == {"items": ["a", "b"]}

    @pytest.mark.asyncio
    async def test_generate_list_response_is_wrapped_in_items(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(audit_log, "log", MagicMock())
        backend = MCPBackend()
        monkeypatch.setattr(
            backend,
            "_call_tool",
            AsyncMock(return_value={"content": [{"type": "text", "text": '["one", "two"]'}]}),
        )
        assert await backend.generate("choose_checks") == {"items": ["one", "two"]}

    @pytest.mark.asyncio
    async def test_generate_primitive_json_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        audit = MagicMock()
        monkeypatch.setattr(audit_log, "log", audit)
        backend = MCPBackend()
        monkeypatch.setattr(
            backend,
            "_call_tool",
            AsyncMock(return_value={"content": [{"type": "text", "text": "42"}]}),
        )
        assert await backend.generate("choose_checks") is None
        assert audit.call_args.kwargs["parsed_response"] is None

    @pytest.mark.asyncio
    async def test_generate_skips_non_text_items(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(audit_log, "log", MagicMock())
        backend = MCPBackend()
        content = ["junk", {"type": "image", "text": "ignored"}, {"type": "text", "text": '{"ok": true}'}]
        monkeypatch.setattr(backend, "_call_tool", AsyncMock(return_value={"content": content}))
        assert await backend.generate("choose_checks") == {"ok": True}

    @pytest.mark.asyncio
    async def test_generate_empty_content_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(audit_log, "log", MagicMock())
        backend = MCPBackend()
        monkeypatch.setattr(backend, "_call_tool", AsyncMock(return_value={"content": []}))
        assert await backend.generate("choose_checks") is None

    @pytest.mark.asyncio
    async def test_generate_invalid_json_logs_audit_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        audit = MagicMock()
        monkeypatch.setattr(audit_log, "log", audit)
        backend = MCPBackend()
        monkeypatch.setattr(
            backend,
            "_call_tool",
            AsyncMock(return_value={"content": [{"type": "text", "text": "not-json"}]}),
        )
        assert await backend.generate("choose_checks") is None
        kwargs = audit.call_args.kwargs
        assert kwargs["raw_response"] == "not-json"
        assert kwargs["error"]

    @pytest.mark.asyncio
    async def test_generate_empty_server_response_logs_audit_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        audit = MagicMock()
        monkeypatch.setattr(audit_log, "log", audit)
        backend = MCPBackend()
        monkeypatch.setattr(backend, "_call_tool", AsyncMock(return_value=None))
        assert await backend.generate("choose_checks") is None
        assert audit.call_args.kwargs["error"] == "Empty response from MCP server"


class TestHealth:
    @pytest.mark.asyncio
    async def test_health_true_when_server_reports_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        monkeypatch.setattr(
            backend,
            "_call_tool",
            AsyncMock(return_value={"content": [{"type": "text", "text": '{"ok": true}'}]}),
        )
        assert await backend.health() is True

    @pytest.mark.asyncio
    async def test_health_false_when_server_reports_not_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        monkeypatch.setattr(
            backend,
            "_call_tool",
            AsyncMock(return_value={"content": [{"type": "text", "text": '{"ok": false}'}]}),
        )
        assert await backend.health() is False

    @pytest.mark.asyncio
    async def test_health_concatenates_dict_items_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        content = ["skip-me", {"text": '{"ok": true}'}]
        monkeypatch.setattr(backend, "_call_tool", AsyncMock(return_value={"content": content}))
        assert await backend.health() is True

    @pytest.mark.asyncio
    async def test_health_false_on_empty_result(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        monkeypatch.setattr(backend, "_call_tool", AsyncMock(return_value=None))
        assert await backend.health() is False

    @pytest.mark.asyncio
    async def test_health_false_on_invalid_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        monkeypatch.setattr(
            backend,
            "_call_tool",
            AsyncMock(return_value={"content": [{"type": "text", "text": "not-json"}]}),
        )
        assert await backend.health() is False

    @pytest.mark.asyncio
    async def test_health_false_on_empty_text(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        monkeypatch.setattr(
            backend,
            "_call_tool",
            AsyncMock(return_value={"content": [{"type": "text", "text": "  "}]}),
        )
        assert await backend.health() is False

    @pytest.mark.asyncio
    async def test_health_false_when_call_tool_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend = MCPBackend()
        monkeypatch.setattr(backend, "_call_tool", AsyncMock(side_effect=RuntimeError("boom")))
        assert await backend.health() is False


class TestClose:
    @pytest.mark.asyncio
    async def test_close_without_process_is_noop(self) -> None:
        backend = MCPBackend()
        await backend.close()
        assert backend._process is None
        assert backend._stderr_task is None

    @pytest.mark.asyncio
    async def test_close_swallows_finished_stderr_task_exception(self) -> None:
        async def failing() -> None:
            raise ValueError("drain failed")

        task = asyncio.create_task(failing())
        await asyncio.sleep(0)
        backend = MCPBackend()
        backend._stderr_task = task
        await backend.close()
        assert backend._stderr_task is None

    @pytest.mark.asyncio
    async def test_close_terminates_process_and_clears_pid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PROCESS_PID", 4242)
        process = _FakeProcess(pid=4242)
        backend = _backend_with_process(process)

        await backend.close()

        assert process.terminated is True
        assert process.wait_calls == 1
        assert provider._MCP_PROCESS_PID is None
        assert backend._process is None
        assert backend._stdin is None
        assert backend._stdout is None

    @pytest.mark.asyncio
    async def test_close_kills_process_when_wait_times_out(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PROCESS_PID", 4242)
        process = _FakeProcess(pid=4242, wait_error=asyncio.TimeoutError())
        backend = _backend_with_process(process)

        await backend.close()

        assert process.killed is True
        assert backend._process is None

    @pytest.mark.asyncio
    async def test_close_keeps_foreign_pid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(provider, "_MCP_PROCESS_PID", 9999)
        process = _FakeProcess(pid=4242)
        backend = _backend_with_process(process)

        await backend.close()

        assert provider._MCP_PROCESS_PID == 9999
