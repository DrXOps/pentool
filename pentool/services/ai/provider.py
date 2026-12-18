"""AI-backend providers.

AIBackend — abstract base class.
MCPBackend — an implementation backed by an external MCP server (llama-cpp-python + mcp SDK).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from abc import ABC, abstractmethod
from typing import Any

from pentool.services.ai.prompts import REGISTRY

log = logging.getLogger(__name__)

# Module-level handle to the "currently alive" MCP subprocess PID, so the
# Dashboard's MCP status LED can show RUNNING without owning a backend
# instance. start()/close() keep it in sync; is_mcp_running() also verifies
# the PID is actually alive.
_MCP_PROCESS_PID: int | None = None

# Counter of active MCP requests — incremented before generate, decremented
# after. ActivityIndicator.AI watches it: it blinks only while > 0.
_MCP_PENDING_REQUESTS: int = 0


def is_mcp_busy() -> bool:
    """True if there are pending AI requests being processed."""
    return _MCP_PENDING_REQUESTS > 0


def is_mcp_running() -> bool:
    """True if an MCP subprocess is currently alive in this process."""
    global _MCP_PROCESS_PID
    pid = _MCP_PROCESS_PID
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        _MCP_PROCESS_PID = None  # stale — process died while we weren't looking
        return False


class AIBackend(ABC):
    """Abstract AI backend."""

    @abstractmethod
    async def generate(self, task_name: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Call AI for task_name with the given context.

        Returns the parsed JSON response, or None on error/timeout.
        """

    @abstractmethod
    async def health(self) -> bool:
        """Check the backend is alive and responding."""

    @abstractmethod
    async def close(self) -> None:
        """Release resources."""


class MCPBackend(AIBackend):
    """MCP client: talks to an external MCP server over stdio (JSON-RPC)."""

    def __init__(self, mcp_cmd: list[str] | None = None) -> None:
        self._process: asyncio.subprocess.Process | None = None
        self._mcp_cmd = mcp_cmd
        self._stdin: Any = None  # asyncio StreamWriter (process stdin)
        self._stdout: Any = None  # asyncio StreamReader (process stdout)
        self._max_restarts: int = 3  # maximum consecutive restarts
        self._restart_count: int = 0  # restart counter for this session
        self._req_id: int = 0
        self._io_lock: asyncio.Lock | None = None
        self._stderr_task: asyncio.Task | None = None

    async def start(self) -> bool:
        """Start the MCP server as a subprocess."""
        if not self._mcp_cmd:
            log.error("MCPBackend: команда запуска MCP-сервера не задана")
            return False
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self._mcp_cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            # stdin/stdout from create_subprocess_exec are asyncio
            # StreamWriter/StreamReader, correctly bound to the event loop.
            self._stdin = self._process.stdin
            self._stdout = self._process.stdout
            self._stderr_task = asyncio.create_task(self._drain_stderr())
            global _MCP_PROCESS_PID
            _MCP_PROCESS_PID = self._process.pid
            log.info("MCP-сервер запущен (PID=%s)", self._process.pid)
            return True
        except Exception as exc:
            log.error("MCPBackend: не удалось запустить сервер: %s", exc)
            return False

    async def _drain_stderr(self) -> None:
        """Drain the MCP server's stderr so it never blocks on a full pipe."""
        try:
            assert self._process is not None and self._process.stderr is not None
            while True:
                line = await self._process.stderr.readline()
                if not line:
                    break
                log.debug("MCP stderr: %s", line.decode("utf-8", "replace").rstrip())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("MCP stderr drain stopped: %s", exc)

    async def _ensure_alive(self) -> bool:
        """Check whether the MCP server process is alive. If not — restart it.

        Returns True if the server is alive (or was restarted successfully).
        """
        if self._process is not None and self._process.returncode is None:
            return True  # still alive

        if self._restart_count >= self._max_restarts:
            log.error("MCPBackend: превышен лимит перезапусков (%d)", self._max_restarts)
            return False

        log.warning(
            "MCPBackend: процесс мёртв (rc=%s) — перезапуск %d/%d",
            self._process.returncode if self._process else "?",
            self._restart_count + 1,
            self._max_restarts,
        )
        self._restart_count += 1
        self._process = None
        self._stdin = None
        self._stdout = None
        ok = await self.start()
        if ok:
            # Reset the counter on a successful start after it ran for > 30 sec
            self._restart_count = 0
        return ok

    async def _call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """Call an MCP-server tool over JSON-RPC.

        On a dropped connection — the server is restarted automatically.
        """
        if not await self._ensure_alive():
            log.warning("MCPBackend: сервер не запущен")
            return None
        if self._io_lock is None:
            self._io_lock = asyncio.Lock()
        try:
            async with self._io_lock:
                self._req_id += 1
                req = {
                    "jsonrpc": "2.0",
                    "id": self._req_id,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments},
                }
                payload = json.dumps(req, ensure_ascii=False)
                # process.stdin/stdout from create_subprocess_exec are asyncio
                # StreamWriter/StreamReader, correctly bound to the event loop.
                self._stdin.write((payload + "\n").encode("utf-8"))
                await self._stdin.drain()

                line = await asyncio.wait_for(self._stdout.readline(), timeout=120.0)
                if not line:
                    return None
                resp = json.loads(line.decode("utf-8").strip())
                if "error" in resp:
                    log.error("MCP-сервер вернул ошибку: %s", resp["error"])
                    return None
                return resp.get("result")
        except asyncio.TimeoutError:
            log.warning("MCPBackend: таймаут при вызове tool %s", tool_name)
        except Exception as exc:
            log.error("MCPBackend: ошибка вызова tool %s: %s", tool_name, exc)
        return None

    async def generate(self, task_name: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Call the MCP server for task_name.

        MCP tools/call returns {"content": [{"type":"text","text":"<json>"}]} —
        we pull out and parse `text` so the client gets a clean dict/items.

        Tracks pending request count via _MCP_PENDING_REQUESTS so the
        ActivityIndicator's AI glyph blinks only while a request is in flight.
        """
        from pentool.services.ai.audit_log import log as audit_log

        global _MCP_PENDING_REQUESTS

        task = REGISTRY.get(task_name)
        if not task:
            log.warning("MCPBackend: неизвестная задача %s", task_name)
            return None

        prompt_data = {
            "task": task_name,
            "system_prompt": task.system_prompt,
            "max_tokens": task.max_tokens,
            "temperature": task.temperature,
        }
        if context:
            prompt_data["context"] = context

        _MCP_PENDING_REQUESTS += 1
        try:
            resp = await self._call_tool("generate_payload", prompt_data)
        finally:
            _MCP_PENDING_REQUESTS -= 1

        if not resp:
            audit_log(task=task_name, prompt_data=prompt_data, error="Empty response from MCP server")
            return None
        # tools/call → {"content": [{"type":"text","text":"<json>"}], ...}
        try:
            content = resp.get("content") or []
            text = ""
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text += str(item.get("text", ""))
            parsed = json.loads(text) if text.strip() else None
            result = parsed if isinstance(parsed, dict) else {"items": parsed} if isinstance(parsed, list) else None
            audit_log(
                task=task_name,
                prompt_data=prompt_data,
                raw_response=text,
                parsed_response=result,
            )
            return result
        except Exception as exc:  # noqa: BLE001
            log.error("MCPBackend: не удалось распарсить ответ: %s", exc)
            audit_log(
                task=task_name,
                prompt_data=prompt_data,
                raw_response=text if "text" in locals() else "",
                error=str(exc),
            )
            return None

    async def health(self) -> bool:
        """Check the MCP server health.

        The `health` tool exists on the server (returns {ok, ...}) — use it
        rather than the JSON-RPC `ping` method.
        """
        try:
            result = await self._call_tool("health", {})
            if not result:
                return False
            content = result.get("content") or []
            text = "".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
            try:
                data = json.loads(text) if text.strip() else {}
                return bool(data.get("ok", False))
            except Exception:  # noqa: BLE001
                return False
        except Exception:
            return False

    async def close(self) -> None:
        """Stop the MCP server."""
        global _MCP_PROCESS_PID
        task, self._stderr_task = self._stderr_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                pass
        if self._process:
            try:
                self._process.terminate()
                await asyncio.wait_for(self._process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                self._process.kill()
            log.info("MCP-сервер остановлен (PID=%s)", self._process.pid)
            if _MCP_PROCESS_PID == self._process.pid:
                _MCP_PROCESS_PID = None
            self._process = None
            self._stdin = None
            self._stdout = None
