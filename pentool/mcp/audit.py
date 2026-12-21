"""Append-only JSONL audit log for MCP tool calls."""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MAX_BYTES = 5 * 1024 * 1024
_KEEP = 3
_ARG_STR_LIMIT = 300


def audit_path() -> Path:
    """Resolve the audit log path lazily (env override wins)."""
    override = os.environ.get("PENTOOL_MCP_AUDIT_PATH", "")
    if override:
        return Path(override)
    return Path.home() / ".config" / "pentool" / "logs" / "mcp_audit.jsonl"


def _shrink(value: Any, _depth: int = 0) -> Any:
    """Recursively cut long strings and cap nesting depth."""
    if _depth > 6:
        return value
    if isinstance(value, str):
        if len(value) > _ARG_STR_LIMIT:
            return value[:_ARG_STR_LIMIT] + "\u2026"
        return value
    if isinstance(value, dict):
        return {k: _shrink(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_shrink(v, _depth + 1) for v in value]
    return value


def rotate_if_needed(path: Path) -> None:
    """Rotate the audit log once it exceeds _MAX_BYTES bytes."""
    try:
        if not path.exists() or path.stat().st_size <= _MAX_BYTES:
            return
    except OSError as exc:
        print(f"[mcp-audit] rotate check failed: {exc}", file=sys.stderr)
        return
    try:
        for i in range(_KEEP - 1, 0, -1):
            src = path.with_name(f"{path.name}.{i}")
            if src.exists():
                os.replace(src, path.with_name(f"{path.name}.{i + 1}"))
        os.replace(path, path.with_name(f"{path.name}.1"))
    except OSError as exc:
        print(f"[mcp-audit] rotate failed: {exc}", file=sys.stderr)


def write_audit(
    tool: str,
    args: dict,
    duration_ms: int,
    ok: bool,
    error: str | None = None,
    job_id: str | None = None,
    unsafe_any_host: bool = False,
    read_only: bool = False,
) -> None:
    """Append one JSONL record for an MCP tool call. Never raises."""
    try:
        try:
            from pentool.mcp.masking import mask_value
        except ImportError:
            mask_value = None  # type: ignore[assignment]
        if mask_value is not None:
            args = mask_value(args)

        record = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "tool": tool,
            "args": _shrink(args),
            "duration_ms": int(duration_ms),
            "ok": bool(ok),
            "error": error,
            "job_id": job_id,
            "unsafe_any_host": bool(unsafe_any_host),
            "read_only": bool(read_only),
        }
        path = audit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        rotate_if_needed(path)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.chmod(path, 0o600)
        except OSError as exc:
            logger.debug("mcp audit chmod failed: %s", exc)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:
        print(f"[mcp-audit] write failed: {exc}", file=sys.stderr)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("mcp audit write failed", exc_info=True)
        print(f"[mcp-audit] unexpected audit failure: {exc}", file=sys.stderr)
