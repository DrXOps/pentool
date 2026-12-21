"""Pure-python stdio JSON-RPC 2.0 MCP server for Pentool.

stdout carries ONLY JSON lines; logging goes to stderr.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, TextIO

from pentool.mcp.runtime import Runtime, RuntimeConfig
from pentool.mcp.tools import TOOLS, call_tool

logger = logging.getLogger(__name__)

SERVER_INFO = {"name": "pentool", "version": "0.6.3"}
MODERN_PROTOCOL = "2026-07-28"
LEGACY_PROTOCOL = "2024-11-05"
MAX_TEXT = 8000
MAX_STRUCTURED = 100_000


def _write(out: TextIO, payload: dict[str, Any]) -> None:
    out.write(json.dumps(payload) + "\n")
    out.flush()


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _text_result(result: dict[str, Any]) -> dict[str, Any]:
    payload = json.dumps(result, default=str)
    if len(payload) <= MAX_TEXT:
        text = payload
    else:
        text = payload[:MAX_TEXT]
    structured = result if len(payload) <= MAX_STRUCTURED else {"truncated": True, "preview": payload[:MAX_TEXT]}
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": False,
    }


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _handle(msg: dict[str, Any], rt: Runtime) -> dict[str, Any] | None:
    """Return a JSON-RPC response, or None for notifications."""
    has_id = "id" in msg
    msg_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if method == "server/discover":
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        version = meta.get("protocolVersion") or meta.get("version") or MODERN_PROTOCOL
        result = {
            "protocolVersion": version,
            "serverInfo": dict(SERVER_INFO),
            "capabilities": {"tools": {}},
            "resultType": "complete",
        }
        return _result(msg_id, result) if has_id else None

    if method == "initialize":
        result = {
            "protocolVersion": LEGACY_PROTOCOL,
            "serverInfo": dict(SERVER_INFO),
            "capabilities": {"tools": {}},
        }
        return _result(msg_id, result) if has_id else None

    if method in ("notifications/initialized", "notifications/cancelled"):
        return None

    if method == "tools/list":
        # The allowlist narrows what the agent can see, not only what it can call.
        visible = [tool for tool in TOOLS if rt.allowed(tool["name"])]
        return _result(msg_id, {"tools": visible}) if has_id else None

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(name, str):
            return _result(msg_id, _tool_error("missing_tool_name")) if has_id else None
        result = call_tool(name, arguments, rt=rt)
        if isinstance(result, dict) and "error" in result:
            return _result(msg_id, _tool_error(str(result["error"]))) if has_id else None
        return _result(msg_id, _text_result(result)) if has_id else None

    if not has_id:
        logger.debug("ignoring unknown notification %s", method)
        return None
    logger.warning("unknown method %s", method)
    return _error(msg_id, -32601, "Method not found")


def serve(
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    db_path: str | None = None,
    read_only: bool = True,
    *,
    allow_active: bool = False,
    unsafe_any_host: bool = False,
    allowlist: list[str] | None = None,
    export_dir: str | None = None,
) -> None:
    """Serve MCP over stdio: one JSON-RPC message per line in, JSON lines out."""
    if stdin is None:
        stdin = sys.stdin
    if stdout is None:
        stdout = sys.stdout
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=False)
    rt = Runtime(
        RuntimeConfig(
            db_path=db_path,
            read_only=read_only and not allow_active,
            allow_active=allow_active,
            unsafe_any_host=unsafe_any_host,
            allowlist=allowlist,
            export_dir=export_dir,
        )
    )
    logger.info(
        "pentool mcp server starting (read_only=%s allow_active=%s unsafe_any_host=%s)",
        rt.read_only,
        rt.allow_active,
        rt.unsafe_any_host,
    )
    try:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except (json.JSONDecodeError, ValueError) as exc:
                logger.warning("parse error: %s", exc)
                _write(stdout, _error(None, -32700, "Parse error"))
                continue
            if not isinstance(msg, dict):
                _write(stdout, _error(None, -32600, "Invalid Request"))
                continue
            try:
                response = _handle(msg, rt)
            except Exception as exc:  # defensive: keep the server alive
                logger.exception("handler failure: %s", exc)
                response = (
                    _error(msg.get("id"), -32603, "Internal error")
                    if "id" in msg
                    else None
                )
            if response is not None:
                _write(stdout, response)
    finally:
        rt.shutdown()


__all__ = ["serve"]
